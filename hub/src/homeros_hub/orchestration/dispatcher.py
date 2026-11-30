from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from homeros_hub.api.events import EventBroadcaster
from homeros_hub.db.models import Chapter, Chunk, Job, Worker
from homeros_hub.orchestration.assembler import AssemblyError, assemble_chapter
from homeros_hub.orchestration.progress import build_job_progress_snapshot
from homeros_hub.workers.client import WorkerClient, WorkerSynthesisError

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = ("queued", "processing", "assembling")
TERMINAL_JOB_STATUSES = frozenset({"cancelled", "failed", "completed"})


class JobNotFoundError(LookupError):
    """Raised when a requested job does not exist."""


class JobStateConflictError(ValueError):
    """Raised when a job state transition is not allowed in its current status."""


@dataclass(frozen=True)
class LeasedChunk:
    job_id: str
    job_slug: str
    job_category: str
    chapter_id: str
    chapter_index: int
    chunk_id: str
    chunk_index: int
    text: str
    voice_id: str
    voice_hash: str
    lang: str
    speed: float
    worker_id: str
    worker_base_url: str


@dataclass(frozen=True)
class PendingAssembly:
    job_id: str
    job_slug: str
    job_category: str
    chapter_id: str
    chapter_index: int
    ordered_wavs: list[Path]
    work_ch_dir: Path


@dataclass(frozen=True)
class _JobSnapshot:
    id: str
    slug: str
    category: str
    engine: str
    voice_id: str
    voice_hash: str
    speed: float
    execution_mode: str
    target_worker_id: str | None


@dataclass(frozen=True)
class _WorkerSnapshot:
    id: str
    base_url: str
    engine: str | None
    voices_json: str


def _parse_worker_voices(voices_json: str) -> list[dict[str, object]]:
    try:
        raw = json.loads(voices_json)
    except json.JSONDecodeError:
        return []
    return raw if isinstance(raw, list) else []


def _find_matching_voice_lang(
    *,
    worker_engine: str | None,
    voices_json: str,
    engine: str,
    voice_id: str,
    voice_hash: str,
) -> str | None:
    if worker_engine != engine:
        return None
    for voice in _parse_worker_voices(voices_json):
        if (
            isinstance(voice, dict)
            and voice.get("id") == voice_id
            and voice.get("voice_hash") == voice_hash
        ):
            lang = voice.get("lang")
            return str(lang) if lang else "en-us"
    return None


def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class HybridDispatcher:
    """Hybrid chunk dispatcher supporting both `dedicated` and `distributed` modes.

    Includes:
    - Atomic SQLite chunk claiming so two workers never receive the same chunk.
    - Concurrent multi-worker execution in `distributed` mode gated by exact
      `(engine, voice_id, voice_hash)` matching.
    - Background lease reaper (10s default interval, 90s default lease) with
      `max_retries = 3` failure escalation.
    - Startup crash recovery resetting stale `leased` chunks and resuming
      unfinished `processing` / `assembling` jobs without re-synthesizing
      completed chunks or assembled chapters.
    """

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        worker_client: WorkerClient,
        data_dir: Path,
        poll_interval_seconds: float = 0.5,
        lease_seconds: int = 90,
        reaper_interval_seconds: float = 10.0,
        max_retries: int = 3,
        event_broadcaster: EventBroadcaster | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worker_client = worker_client
        self._data_dir = data_dir.resolve()
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._reaper_interval_seconds = reaper_interval_seconds
        self._max_retries = max_retries
        self._event_broadcaster = event_broadcaster

        self._dispatch_task: asyncio.Task[None] | None = None
        self._reaper_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

        self._in_flight_tasks: set[asyncio.Task[None]] = set()
        self._in_flight_by_chunk: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._in_flight_chunks_by_job: dict[str, set[asyncio.Task[None]]] = {}
        self._in_flight_assemblies_by_job: dict[str, set[asyncio.Task[None]]] = {}
        self._in_flight_worker_ids: set[str] = set()
        self._assembling_chapters: set[str] = set()
        self._chapter_assembly_locks: dict[str, asyncio.Lock] = {}

    def _get_chapter_lock(self, chapter_id: str) -> asyncio.Lock:
        lock = self._chapter_assembly_locks.get(chapter_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chapter_assembly_locks[chapter_id] = lock
        return lock

    def is_worker_in_flight(self, worker_id: str) -> bool:
        return worker_id in self._in_flight_worker_ids

    def notify(self) -> None:
        self._wake_event.set()

    def start(self) -> None:
        if self._dispatch_task is not None and not self._dispatch_task.done():
            return
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._dispatch_task = asyncio.create_task(self._run_dispatch_loop())
        self._reaper_task = asyncio.create_task(self._run_reaper_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

        tasks_to_cancel: list[asyncio.Task[None]] = []
        if self._dispatch_task is not None:
            tasks_to_cancel.append(self._dispatch_task)
            self._dispatch_task = None
        if self._reaper_task is not None:
            tasks_to_cancel.append(self._reaper_task)
            self._reaper_task = None
        tasks_to_cancel.extend(list(self._in_flight_tasks))

        for task in tasks_to_cancel:
            if not task.done():
                task.cancel()

        for task in tasks_to_cancel:
            with contextlib.suppress(asyncio.CancelledError):
                await task

        self._in_flight_tasks.clear()
        self._in_flight_by_chunk.clear()
        self._in_flight_chunks_by_job.clear()
        self._in_flight_assemblies_by_job.clear()
        self._in_flight_worker_ids.clear()
        self._assembling_chapters.clear()
        self._chapter_assembly_locks.clear()

    @staticmethod
    def _cancel_task_threadsafe(task: asyncio.Task[None]) -> None:
        if task.done():
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        task_loop = task.get_loop()
        if running_loop is task_loop:
            task.cancel()
        elif not task_loop.is_closed():
            task_loop.call_soon_threadsafe(task.cancel)

    def _cancel_in_flight_tasks(self, tasks_to_cancel: list[tuple[str, str]]) -> None:
        for chunk_id, expected_worker_id in tasks_to_cancel:
            entry = self._in_flight_by_chunk.get(chunk_id)
            if entry is not None:
                in_flight_worker_id, task = entry
                if in_flight_worker_id == expected_worker_id and not task.done():
                    self._cancel_task_threadsafe(task)

    def _publish_events(self, events: list[tuple[str, dict[str, object]]]) -> None:
        if self._event_broadcaster is None:
            return
        for event_name, payload in events:
            self._event_broadcaster.publish(event_name, payload)

    @staticmethod
    def _worker_updated_event(worker: Worker) -> tuple[str, dict[str, object]]:
        return (
            "worker.updated",
            {
                "worker_id": worker.id,
                "status": worker.status,
                "device_type": worker.device_type,
            },
        )

    def _release_idle_workers(
        self, session: Session, worker_ids: set[str]
    ) -> list[tuple[str, dict[str, object]]]:
        worker_events: list[tuple[str, dict[str, object]]] = []
        for wid in worker_ids:
            if self.is_worker_in_flight(wid):
                continue
            other_lease = session.scalar(
                select(Chunk.id).where(Chunk.worker_id == wid, Chunk.status == "leased").limit(1)
            )
            if other_lease is None:
                worker = session.get(Worker, wid)
                if worker is not None and worker.status == "busy":
                    worker.status = "online"
                    worker_events.append(self._worker_updated_event(worker))
        return worker_events

    def _release_job_leased_chunks(
        self,
        session: Session,
        job_id: str,
        *,
        exclude_chunk_id: str | None = None,
    ) -> tuple[list[tuple[str, str]], list[tuple[str, dict[str, object]]]]:
        stmt = select(Chunk).where(Chunk.job_id == job_id, Chunk.status == "leased")
        if exclude_chunk_id is not None:
            stmt = stmt.where(Chunk.id != exclude_chunk_id)

        leased_chunks = list(session.scalars(stmt))
        if not leased_chunks:
            return [], []

        released_worker_ids: set[str] = set()
        tasks_to_cancel: list[tuple[str, str]] = []
        for chunk in leased_chunks:
            if chunk.worker_id is not None:
                released_worker_ids.add(chunk.worker_id)
                tasks_to_cancel.append((chunk.id, chunk.worker_id))
            chunk.status = "pending"
            chunk.worker_id = None
            chunk.leased_at = None
            chunk.lease_expires_at = None

        session.flush()
        worker_events = self._release_idle_workers(session, released_worker_ids)
        return tasks_to_cancel, worker_events

    def _reconcile_job_progress(
        self,
        session: Session,
        job: Job,
        *,
        reset_non_completed_chunks: bool,
        now: datetime,
    ) -> tuple[list[Chapter], bool, set[str]]:
        chapters = list(
            session.scalars(
                select(Chapter)
                .where(Chapter.job_id == job.id)
                .order_by(Chapter.chapter_index.asc())
            )
        )
        has_ready_assembly = False
        total_completed_chunks = 0
        released_worker_ids: set[str] = set()

        for chapter in chapters:
            if chapter.status == "assembled":
                total_completed_chunks += chapter.total_chunks
                continue

            ch_chunks = list(
                session.scalars(
                    select(Chunk)
                    .where(Chunk.chapter_id == chapter.id)
                    .order_by(Chunk.chunk_index.asc())
                )
            )
            for ch_chunk in ch_chunks:
                if ch_chunk.status == "completed":
                    wav_exists = (
                        ch_chunk.wav_path is not None
                        and (self._data_dir / ch_chunk.wav_path).exists()
                    )
                    if not wav_exists:
                        if reset_non_completed_chunks and ch_chunk.worker_id is not None:
                            released_worker_ids.add(ch_chunk.worker_id)
                        ch_chunk.status = "pending"
                        ch_chunk.wav_path = None
                        if reset_non_completed_chunks:
                            ch_chunk.worker_id = None
                            ch_chunk.leased_at = None
                            ch_chunk.lease_expires_at = None
                            ch_chunk.retry_count = 0
                elif reset_non_completed_chunks:
                    if ch_chunk.worker_id is not None:
                        released_worker_ids.add(ch_chunk.worker_id)
                    ch_chunk.status = "pending"
                    ch_chunk.worker_id = None
                    ch_chunk.leased_at = None
                    ch_chunk.lease_expires_at = None
                    ch_chunk.retry_count = 0

            completed_in_ch = sum(1 for c in ch_chunks if c.status == "completed")
            chapter.completed_chunks = completed_in_ch
            total_completed_chunks += completed_in_ch

            if completed_in_ch == chapter.total_chunks and chapter.total_chunks > 0:
                has_ready_assembly = True
                if reset_non_completed_chunks or chapter.status == "pending":
                    chapter.status = "processing"
            elif completed_in_ch > 0:
                chapter.status = "processing"
            else:
                chapter.status = "pending"

        assembled_count = sum(1 for ch in chapters if ch.status == "assembled")
        job.completed_chapters = assembled_count
        job.completed_chunks = total_completed_chunks
        job.updated_at = now
        return chapters, has_ready_assembly, released_worker_ids

    def cancel_job(self, job_id: str) -> None:
        now = datetime.now(UTC)
        pending_events: list[tuple[str, dict[str, object]]] = []
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise JobNotFoundError(f"Job {job_id!r} not found.")
            if job.status == "completed":
                raise JobStateConflictError("Cannot cancel a completed job.")

            if job.status != "cancelled":
                job.status = "cancelled"
                job.updated_at = now
                _, worker_events = self._release_job_leased_chunks(session, job.id)
                pending_events.extend(worker_events)
                snapshot = build_job_progress_snapshot(session, job.id)
                if snapshot is not None:
                    pending_events.append(("job.progress", snapshot.to_progress_payload()))
                session.commit()

        self._publish_events(pending_events)

    def retry_job(self, job_id: str) -> None:
        now = datetime.now(UTC)
        pending_events: list[tuple[str, dict[str, object]]] = []
        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise JobNotFoundError(f"Job {job_id!r} not found.")
            if job.status == "completed":
                raise JobStateConflictError("Cannot retry a completed job.")
            if job.status in ACTIVE_JOB_STATUSES:
                raise JobStateConflictError(f"Job is already active (status={job.status!r}).")

            job.status = "queued"
            job.error_message = None
            _, _, released_worker_ids = self._reconcile_job_progress(
                session,
                job,
                reset_non_completed_chunks=True,
                now=now,
            )
            session.flush()
            pending_events.extend(self._release_idle_workers(session, released_worker_ids))
            snapshot = build_job_progress_snapshot(session, job.id)
            if snapshot is not None:
                pending_events.append(("job.progress", snapshot.to_progress_payload()))
            session.commit()

        self._publish_events(pending_events)
        self.notify()

    def _safe_remove_dir(self, path: Path) -> None:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._data_dir) or resolved == self._data_dir:
            return
        if resolved.is_dir():
            shutil.rmtree(resolved, ignore_errors=True)
        elif resolved.exists():
            resolved.unlink(missing_ok=True)

    async def delete_job(self, job_id: str) -> None:
        tasks_to_cancel: list[tuple[str, str]] = []
        pending_events: list[tuple[str, dict[str, object]]] = []
        paths_to_remove: list[Path] = []

        with self._session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise JobNotFoundError(f"Job {job_id!r} not found.")

            tasks_to_cancel, worker_events = self._release_job_leased_chunks(session, job.id)
            pending_events.extend(worker_events)

            paths_to_remove = [
                self._data_dir / "uploads" / job.id,
                self._data_dir / "work" / job.id,
                self._data_dir / "library" / job.category / f"{job.slug}_{job.id[:8]}",
            ]

            session.delete(job)
            session.commit()

        active_tasks: set[asyncio.Task[None]] = set()
        cancelled_worker_ids: set[str] = set()

        for chunk_id, expected_worker_id in tasks_to_cancel:
            cancelled_worker_ids.add(expected_worker_id)
            entry = self._in_flight_by_chunk.get(chunk_id)
            if entry is not None:
                in_flight_worker_id, task = entry
                if in_flight_worker_id == expected_worker_id and not task.done():
                    active_tasks.add(task)

        for task in list(self._in_flight_chunks_by_job.get(job_id, ())):
            if not task.done():
                active_tasks.add(task)

        for task in list(self._in_flight_assemblies_by_job.get(job_id, ())):
            if not task.done():
                active_tasks.add(task)

        for task in active_tasks:
            self._cancel_task_threadsafe(task)

        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

        if cancelled_worker_ids:
            with self._session_factory() as session:
                restored_events = self._release_idle_workers(session, cancelled_worker_ids)
                if restored_events:
                    session.commit()
                    pending_events.extend(restored_events)

        self._publish_events(pending_events)

        for target_path in paths_to_remove:
            self._safe_remove_dir(target_path)

    def recover_on_startup(self) -> dict[str, int]:
        """Reset stale leases and reconcile unfinished jobs on Hub boot."""
        now = datetime.now(UTC)
        recovered_chunks = 0
        reset_workers = 0
        resumed_jobs = 0

        with self._session_factory() as session:
            stale_chunks = list(session.scalars(select(Chunk).where(Chunk.status == "leased")))
            for chunk in stale_chunks:
                chunk.status = "pending"
                chunk.worker_id = None
                chunk.leased_at = None
                chunk.lease_expires_at = None
                recovered_chunks += 1

            busy_workers = list(session.scalars(select(Worker).where(Worker.status == "busy")))
            for worker in busy_workers:
                worker.status = "online"
                reset_workers += 1

            unfinished_jobs = list(
                session.scalars(select(Job).where(Job.status.in_(ACTIVE_JOB_STATUSES)))
            )
            for job in unfinished_jobs:
                resumed_jobs += 1
                chapters, has_ready_assembly, _ = self._reconcile_job_progress(
                    session,
                    job,
                    reset_non_completed_chunks=False,
                    now=now,
                )

                if job.total_chapters > 0 and job.completed_chapters == job.total_chapters:
                    total_duration = sum(ch.duration_seconds or 0.0 for ch in chapters)
                    job.status = "completed"
                    job.duration_seconds = round(total_duration, 3)
                    job.completed_at = now
                elif job.status == "assembling" and not has_ready_assembly:
                    job.status = "processing"

            session.commit()

        if recovered_chunks or reset_workers or resumed_jobs:
            logger.info(
                "Startup crash recovery: reset %d leased chunks, %d busy workers, "
                "reconciled %d unfinished jobs.",
                recovered_chunks,
                reset_workers,
                resumed_jobs,
            )
        return {
            "recovered_chunks": recovered_chunks,
            "reset_workers": reset_workers,
            "resumed_jobs": resumed_jobs,
        }

    def reap_expired_leases(self, now: datetime | None = None) -> int:
        """Scan for expired leased chunks, returning them to pending or failing at max_retries."""
        utc_now = _to_utc(now)
        reaped = 0
        tasks_to_cancel: list[tuple[str, str]] = []
        pending_events: list[tuple[str, dict[str, object]]] = []
        affected_jobs: dict[str, bool] = {}

        with self._session_factory() as session:
            expired_chunks = list(
                session.scalars(
                    select(Chunk).where(
                        Chunk.status == "leased",
                        Chunk.lease_expires_at.is_not(None),
                        Chunk.lease_expires_at <= utc_now,
                    )
                )
            )
            if not expired_chunks:
                return 0

            for chunk in expired_chunks:
                if chunk.status != "leased":
                    continue

                job = session.get(Job, chunk.job_id)
                if job is not None and job.status in TERMINAL_JOB_STATUSES:
                    # Do not increment retry_count, overwrite error_message, or mark workers
                    # offline for terminal jobs; clear orphaned leases and release idle workers.
                    expired_worker_id = chunk.worker_id
                    chunk.status = "pending"
                    chunk.worker_id = None
                    chunk.leased_at = None
                    chunk.lease_expires_at = None
                    session.flush()
                    if expired_worker_id is not None:
                        pending_events.extend(
                            self._release_idle_workers(session, {expired_worker_id})
                        )
                        tasks_to_cancel.append((chunk.id, expired_worker_id))
                    continue

                expired_worker_id = chunk.worker_id
                chunk.worker_id = None
                chunk.leased_at = None
                chunk.lease_expires_at = None

                chapter = session.get(Chapter, chunk.chapter_id)
                job_failed = False

                chunk.retry_count += 1
                if chunk.retry_count >= self._max_retries:
                    chunk.status = "failed"
                    if chapter is not None:
                        chapter.status = "failed"
                    if job is not None:
                        ch_num = chapter.chapter_index if chapter is not None else "?"
                        job.status = "failed"
                        job.error_message = (
                            f"Chunk {chunk.chunk_index} in chapter {ch_num} failed after "
                            f"{chunk.retry_count} attempts (worker lease expired)."
                        )
                        job.updated_at = utc_now
                        job_failed = True
                else:
                    chunk.status = "pending"
                    if job is not None:
                        job.updated_at = utc_now

                if expired_worker_id is not None:
                    worker = session.get(Worker, expired_worker_id)
                    if worker is not None and worker.status == "busy":
                        # Mark timed-out worker offline until next health check recovers it,
                        # preventing a hung node from immediately re-claiming the chunk.
                        worker.status = "offline"
                        pending_events.append(self._worker_updated_event(worker))
                    tasks_to_cancel.append((chunk.id, expired_worker_id))

                if job_failed and job is not None:
                    sibling_tasks, worker_events = self._release_job_leased_chunks(
                        session,
                        job.id,
                        exclude_chunk_id=chunk.id,
                    )
                    tasks_to_cancel.extend(sibling_tasks)
                    pending_events.extend(worker_events)

                if job is not None:
                    affected_jobs[job.id] = affected_jobs.get(job.id, False) or job_failed

                reaped += 1

            session.flush()
            for affected_job_id, did_fail in affected_jobs.items():
                snapshot = build_job_progress_snapshot(session, affected_job_id)
                if snapshot is None:
                    continue
                if did_fail:
                    pending_events.append(("job.failed", snapshot.to_failed_payload()))
                else:
                    pending_events.append(("job.progress", snapshot.to_progress_payload()))

            session.commit()

        self._cancel_in_flight_tasks(tasks_to_cancel)
        self._publish_events(pending_events)

        return reaped

    async def _run_reaper_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._reaper_interval_seconds,
                )
                break
            except TimeoutError:
                pass

            try:
                reaped = self.reap_expired_leases()
                if reaped > 0:
                    self.notify()
            except Exception:
                logger.exception("Unexpected error in lease reaper loop.")

    async def _run_dispatch_loop(self) -> None:
        while not self._stop_event.is_set():
            did_schedule = False
            try:
                assemblies = self._find_ready_assemblies()
                for assembly in assemblies:
                    if assembly.chapter_id not in self._assembling_chapters:
                        self._spawn_assembly_task(assembly)
                        did_schedule = True

                leased_items = self._lease_available_chunks()
                for leased in leased_items:
                    self._spawn_chunk_task(leased)
                    did_schedule = True
            except Exception:
                logger.exception("Unexpected error in hybrid dispatcher loop.")

            if did_schedule:
                # Yield control so newly spawned tasks start immediately
                await asyncio.sleep(0)
                continue

            self._wake_event.clear()
            try:
                await asyncio.wait_for(
                    self._wake_event.wait(),
                    timeout=self._poll_interval_seconds,
                )
            except TimeoutError:
                continue

    def _spawn_chunk_task(self, leased: LeasedChunk) -> None:
        self._in_flight_worker_ids.add(leased.worker_id)
        task = asyncio.create_task(self._execute_leased_chunk(leased))
        self._in_flight_tasks.add(task)
        self._in_flight_by_chunk[leased.chunk_id] = (leased.worker_id, task)
        self._in_flight_chunks_by_job.setdefault(leased.job_id, set()).add(task)

        def _on_done(done_task: asyncio.Task[None]) -> None:
            self._in_flight_tasks.discard(done_task)
            self._in_flight_worker_ids.discard(leased.worker_id)
            current = self._in_flight_by_chunk.get(leased.chunk_id)
            if current is not None and current[1] is done_task:
                self._in_flight_by_chunk.pop(leased.chunk_id, None)
            job_tasks = self._in_flight_chunks_by_job.get(leased.job_id)
            if job_tasks is not None:
                job_tasks.discard(done_task)
                if not job_tasks:
                    self._in_flight_chunks_by_job.pop(leased.job_id, None)
            if not self._stop_event.is_set():
                self.notify()

        task.add_done_callback(_on_done)

    def _spawn_assembly_task(self, assembly: PendingAssembly) -> None:
        self._assembling_chapters.add(assembly.chapter_id)
        task = asyncio.create_task(self._run_assembly(assembly))
        self._in_flight_tasks.add(task)
        self._in_flight_assemblies_by_job.setdefault(assembly.job_id, set()).add(task)

        def _on_done(done_task: asyncio.Task[None]) -> None:
            self._in_flight_tasks.discard(done_task)
            self._assembling_chapters.discard(assembly.chapter_id)
            job_tasks = self._in_flight_assemblies_by_job.get(assembly.job_id)
            if job_tasks is not None:
                job_tasks.discard(done_task)
                if not job_tasks:
                    self._in_flight_assemblies_by_job.pop(assembly.job_id, None)
            if not self._stop_event.is_set():
                self.notify()

        task.add_done_callback(_on_done)

    async def dispatch_once(self) -> bool:
        """Execute a single synchronous dispatch pass (awaits leased chunks concurrently)."""
        assemblies = self._find_ready_assemblies()
        if assemblies:
            for assembly in assemblies:
                self._assembling_chapters.add(assembly.chapter_id)
            try:
                await asyncio.gather(*(self._run_assembly(a) for a in assemblies))
            finally:
                for assembly in assemblies:
                    self._assembling_chapters.discard(assembly.chapter_id)
            return True

        leased_items = self._lease_available_chunks()
        if not leased_items:
            return False

        for item in leased_items:
            self._in_flight_worker_ids.add(item.worker_id)
        try:
            await asyncio.gather(*(self._execute_leased_chunk(item) for item in leased_items))
        finally:
            for item in leased_items:
                self._in_flight_worker_ids.discard(item.worker_id)

        return True

    def _find_ready_assemblies(self) -> list[PendingAssembly]:
        now = datetime.now(UTC)
        ready: list[PendingAssembly] = []
        pending_events: list[tuple[str, dict[str, object]]] = []

        with self._session_factory() as session:
            active_jobs = list(
                session.scalars(
                    select(Job)
                    .where(Job.status.in_(ACTIVE_JOB_STATUSES))
                    .order_by(Job.created_at.asc())
                )
            )
            mutated = False
            for job in active_jobs:
                chapters = list(
                    session.scalars(
                        select(Chapter)
                        .where(Chapter.job_id == job.id)
                        .order_by(Chapter.chapter_index.asc())
                    )
                )
                if not chapters:
                    continue

                if all(ch.status == "assembled" for ch in chapters):
                    total_duration = sum(ch.duration_seconds or 0.0 for ch in chapters)
                    job.completed_chapters = len(chapters)
                    job.status = "completed"
                    job.duration_seconds = round(total_duration, 3)
                    job.completed_at = now
                    job.updated_at = now
                    mutated = True
                    session.flush()
                    snapshot = build_job_progress_snapshot(session, job.id)
                    if snapshot is not None:
                        pending_events.append(("job.progress", snapshot.to_progress_payload()))
                        pending_events.append(("job.completed", snapshot.to_completed_payload()))
                    continue

                for chapter in chapters:
                    if (
                        chapter.status == "assembled"
                        or chapter.id in self._assembling_chapters
                        or chapter.total_chunks <= 0
                    ):
                        continue

                    ch_chunks = list(
                        session.scalars(
                            select(Chunk)
                            .where(Chunk.chapter_id == chapter.id)
                            .order_by(Chunk.chunk_index.asc())
                        )
                    )
                    if len(ch_chunks) == chapter.total_chunks and all(
                        c.status == "completed" and c.wav_path is not None for c in ch_chunks
                    ):
                        ordered_wavs = [
                            self._data_dir / c.wav_path for c in ch_chunks if c.wav_path is not None
                        ]
                        work_ch_dir = (
                            self._data_dir / "work" / job.id / f"ch_{chapter.chapter_index:03d}"
                        )
                        if job.status != "assembling":
                            job.status = "assembling"
                            job.updated_at = now
                            mutated = True
                            session.flush()
                            snapshot = build_job_progress_snapshot(session, job.id)
                            if snapshot is not None:
                                pending_events.append(
                                    ("job.progress", snapshot.to_progress_payload())
                                )
                        ready.append(
                            PendingAssembly(
                                job_id=job.id,
                                job_slug=job.slug,
                                job_category=job.category,
                                chapter_id=chapter.id,
                                chapter_index=chapter.chapter_index,
                                ordered_wavs=ordered_wavs,
                                work_ch_dir=work_ch_dir,
                            )
                        )

            if mutated:
                session.commit()

        self._publish_events(pending_events)
        return ready

    def _lease_available_chunks(self) -> list[LeasedChunk]:
        now = datetime.now(UTC)
        lease_expires_at = now + timedelta(seconds=self._lease_seconds)
        leased_results: list[LeasedChunk] = []

        with self._session_factory() as session:
            job_rows = list(
                session.scalars(
                    select(Job)
                    .where(Job.status.in_(ACTIVE_JOB_STATUSES))
                    .order_by(Job.created_at.asc())
                )
            )
            if not job_rows:
                return []

            active_jobs = [
                _JobSnapshot(
                    id=j.id,
                    slug=j.slug,
                    category=j.category,
                    engine=j.engine,
                    voice_id=j.voice_id,
                    voice_hash=j.voice_hash,
                    speed=j.speed,
                    execution_mode=j.execution_mode,
                    target_worker_id=j.target_worker_id,
                )
                for j in job_rows
            ]

            worker_rows = list(
                session.scalars(
                    select(Worker)
                    .where(Worker.status == "online")
                    .order_by(Worker.is_local.desc(), Worker.created_at.asc())
                )
            )
            if not worker_rows:
                return []

            online_workers = [
                _WorkerSnapshot(
                    id=w.id,
                    base_url=w.base_url,
                    engine=w.engine,
                    voices_json=w.voices_json,
                )
                for w in worker_rows
            ]

            leased_worker_ids = {
                wid
                for wid in session.scalars(
                    select(Chunk.worker_id).where(
                        Chunk.status == "leased",
                        Chunk.worker_id.is_not(None),
                    )
                )
                if wid is not None
            }
            leased_dedicated_job_ids = set(
                session.scalars(
                    select(Chunk.job_id)
                    .join(Job, Chunk.job_id == Job.id)
                    .where(
                        Chunk.status == "leased",
                        Job.execution_mode == "dedicated",
                    )
                    .distinct()
                )
            )

            reserved_dedicated_workers: dict[str, str] = {
                j.target_worker_id: j.id
                for j in active_jobs
                if j.execution_mode == "dedicated" and j.target_worker_id is not None
            }
            claimed_worker_ids: set[str] = leased_worker_ids | set(self._in_flight_worker_ids)
            claimed_chunk_ids: set[str] = set()

            for job in active_jobs:
                if job.execution_mode == "dedicated":
                    if job.id in leased_dedicated_job_ids:
                        continue

                    candidate: tuple[_WorkerSnapshot, str] | None = None
                    if job.target_worker_id is not None:
                        for w in online_workers:
                            if w.id != job.target_worker_id or w.id in claimed_worker_ids:
                                continue
                            lang = _find_matching_voice_lang(
                                worker_engine=w.engine,
                                voices_json=w.voices_json,
                                engine=job.engine,
                                voice_id=job.voice_id,
                                voice_hash=job.voice_hash,
                            )
                            if lang is not None:
                                candidate = (w, lang)
                            break
                    else:
                        for w in online_workers:
                            if w.id in claimed_worker_ids or w.id in reserved_dedicated_workers:
                                continue
                            lang = _find_matching_voice_lang(
                                worker_engine=w.engine,
                                voices_json=w.voices_json,
                                engine=job.engine,
                                voice_id=job.voice_id,
                                voice_hash=job.voice_hash,
                            )
                            if lang is not None:
                                candidate = (w, lang)
                                break

                    if candidate is None:
                        continue

                    worker_snap, lang = candidate
                    pending_rows = session.execute(
                        select(
                            Chunk.id,
                            Chunk.chunk_index,
                            Chunk.text,
                            Chapter.id,
                            Chapter.chapter_index,
                        )
                        .join(Chapter, Chunk.chapter_id == Chapter.id)
                        .where(
                            Chunk.job_id == job.id,
                            Chunk.status == "pending",
                        )
                        .order_by(Chapter.chapter_index.asc(), Chunk.chunk_index.asc())
                        .limit(1)
                    ).all()
                    if not pending_rows:
                        continue

                    chunk_id, chunk_index, chunk_text, chapter_id, chapter_index = pending_rows[0]
                    if chunk_id in claimed_chunk_ids:
                        continue

                    if self._atomic_claim_pair(
                        session=session,
                        job=job,
                        chapter_id=chapter_id,
                        chunk_id=chunk_id,
                        worker_id=worker_snap.id,
                        bind_target_worker=(job.target_worker_id is None),
                        now=now,
                        lease_expires_at=lease_expires_at,
                    ):
                        claimed_worker_ids.add(worker_snap.id)
                        claimed_chunk_ids.add(chunk_id)
                        reserved_dedicated_workers[worker_snap.id] = job.id
                        leased_dedicated_job_ids.add(job.id)
                        leased_results.append(
                            LeasedChunk(
                                job_id=job.id,
                                job_slug=job.slug,
                                job_category=job.category,
                                chapter_id=chapter_id,
                                chapter_index=chapter_index,
                                chunk_id=chunk_id,
                                chunk_index=chunk_index,
                                text=chunk_text,
                                voice_id=job.voice_id,
                                voice_hash=job.voice_hash,
                                lang=lang,
                                speed=job.speed,
                                worker_id=worker_snap.id,
                                worker_base_url=worker_snap.base_url,
                            )
                        )

                elif job.execution_mode == "distributed":
                    eligible_workers: list[tuple[_WorkerSnapshot, str]] = []
                    for w in online_workers:
                        if w.id in claimed_worker_ids or w.id in reserved_dedicated_workers:
                            continue
                        lang = _find_matching_voice_lang(
                            worker_engine=w.engine,
                            voices_json=w.voices_json,
                            engine=job.engine,
                            voice_id=job.voice_id,
                            voice_hash=job.voice_hash,
                        )
                        if lang is not None:
                            eligible_workers.append((w, lang))

                    if not eligible_workers:
                        continue

                    pending_rows = session.execute(
                        select(
                            Chunk.id,
                            Chunk.chunk_index,
                            Chunk.text,
                            Chapter.id,
                            Chapter.chapter_index,
                        )
                        .join(Chapter, Chunk.chapter_id == Chapter.id)
                        .where(
                            Chunk.job_id == job.id,
                            Chunk.status == "pending",
                        )
                        .order_by(Chapter.chapter_index.asc(), Chunk.chunk_index.asc())
                        .limit(len(eligible_workers))
                    ).all()
                    if not pending_rows:
                        continue

                    for (worker_snap, lang), row in zip(
                        eligible_workers, pending_rows, strict=False
                    ):
                        chunk_id, chunk_index, chunk_text, chapter_id, chapter_index = row
                        if chunk_id in claimed_chunk_ids:
                            continue

                        if self._atomic_claim_pair(
                            session=session,
                            job=job,
                            chapter_id=chapter_id,
                            chunk_id=chunk_id,
                            worker_id=worker_snap.id,
                            bind_target_worker=False,
                            now=now,
                            lease_expires_at=lease_expires_at,
                        ):
                            claimed_worker_ids.add(worker_snap.id)
                            claimed_chunk_ids.add(chunk_id)
                            leased_results.append(
                                LeasedChunk(
                                    job_id=job.id,
                                    job_slug=job.slug,
                                    job_category=job.category,
                                    chapter_id=chapter_id,
                                    chapter_index=chapter_index,
                                    chunk_id=chunk_id,
                                    chunk_index=chunk_index,
                                    text=chunk_text,
                                    voice_id=job.voice_id,
                                    voice_hash=job.voice_hash,
                                    lang=lang,
                                    speed=job.speed,
                                    worker_id=worker_snap.id,
                                    worker_base_url=worker_snap.base_url,
                                )
                            )

        return leased_results

    def _atomic_claim_pair(
        self,
        *,
        session: Session,
        job: _JobSnapshot,
        chapter_id: str,
        chunk_id: str,
        worker_id: str,
        bind_target_worker: bool,
        now: datetime,
        lease_expires_at: datetime,
    ) -> bool:
        """Atomically claim one pending chunk and one online worker in SQLite."""
        worker_res = session.execute(
            update(Worker)
            .where(Worker.id == worker_id, Worker.status == "online")
            .values(status="busy")
        )
        if worker_res.rowcount != 1:
            session.rollback()
            return False

        chunk_res = session.execute(
            update(Chunk)
            .where(Chunk.id == chunk_id, Chunk.status == "pending")
            .values(
                status="leased",
                worker_id=worker_id,
                leased_at=now,
                lease_expires_at=lease_expires_at,
            )
        )
        if chunk_res.rowcount != 1:
            session.rollback()
            return False

        job_values: dict[str, object] = {"updated_at": now}
        if bind_target_worker:
            job_values["target_worker_id"] = worker_id

        # Transition queued -> processing; preserve 'assembling' if another chapter is assembling.
        session.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == "queued")
            .values(status="processing", **job_values)
        )
        session.execute(
            update(Job).where(Job.id == job.id, Job.status != "queued").values(**job_values)
        )
        session.execute(
            update(Chapter)
            .where(Chapter.id == chapter_id, Chapter.status == "pending")
            .values(status="processing")
        )
        session.flush()
        pending_events: list[tuple[str, dict[str, object]]] = []
        worker = session.get(Worker, worker_id)
        if worker is not None:
            pending_events.append(self._worker_updated_event(worker))
        snapshot = build_job_progress_snapshot(session, job.id)
        if snapshot is not None:
            pending_events.append(("job.progress", snapshot.to_progress_payload()))
        session.commit()
        self._publish_events(pending_events)
        return True

    async def _execute_leased_chunk(self, leased: LeasedChunk) -> None:
        try:
            synth = await self._worker_client.synthesize(
                leased.worker_base_url,
                text=leased.text,
                voice_id=leased.voice_id,
                voice_hash=leased.voice_hash,
                lang=leased.lang,
                speed=leased.speed,
            )
        except asyncio.CancelledError:
            worker_events: list[tuple[str, dict[str, object]]] = []
            with self._session_factory() as session:
                other_lease = session.scalar(
                    select(Chunk.id)
                    .where(Chunk.worker_id == leased.worker_id, Chunk.status == "leased")
                    .limit(1)
                )
                if other_lease is None:
                    worker = session.get(Worker, leased.worker_id)
                    if worker is not None and worker.status == "busy":
                        worker.status = "online"
                        worker_events.append(self._worker_updated_event(worker))
                        session.commit()
            self._publish_events(worker_events)
            raise
        except WorkerSynthesisError as exc:
            self._handle_chunk_failure(
                job_id=leased.job_id,
                chapter_id=leased.chapter_id,
                chunk_id=leased.chunk_id,
                worker_id=leased.worker_id,
                error=exc,
            )
            return

        work_ch_dir = self._data_dir / "work" / leased.job_id / f"ch_{leased.chapter_index:03d}"
        wav_path = work_ch_dir / f"chunk_{leased.chunk_index:04d}.wav"
        rel_wav_path = str(wav_path.relative_to(self._data_dir))

        chapter_ready, ordered_wavs = self._mark_chunk_completed(
            job_id=leased.job_id,
            chapter_id=leased.chapter_id,
            chunk_id=leased.chunk_id,
            worker_id=leased.worker_id,
            wav_path=wav_path,
            rel_wav_path=rel_wav_path,
            wav_bytes=synth.wav_bytes,
        )

        if chapter_ready and leased.chapter_id not in self._assembling_chapters:
            self._assembling_chapters.add(leased.chapter_id)
            try:
                await self._run_assembly(
                    PendingAssembly(
                        job_id=leased.job_id,
                        job_slug=leased.job_slug,
                        job_category=leased.job_category,
                        chapter_id=leased.chapter_id,
                        chapter_index=leased.chapter_index,
                        ordered_wavs=ordered_wavs,
                        work_ch_dir=work_ch_dir,
                    )
                )
            finally:
                self._assembling_chapters.discard(leased.chapter_id)

    def _mark_chunk_completed(
        self,
        *,
        job_id: str,
        chapter_id: str,
        chunk_id: str,
        worker_id: str,
        wav_path: Path,
        rel_wav_path: str,
        wav_bytes: bytes,
    ) -> tuple[bool, list[Path]]:
        now = datetime.now(UTC)
        pending_events: list[tuple[str, dict[str, object]]] = []
        with self._session_factory() as session:
            chunk = session.get(Chunk, chunk_id)
            chapter = session.get(Chapter, chapter_id)
            job = session.get(Job, job_id)
            worker = session.get(Worker, worker_id)

            if worker is not None and worker.status == "busy":
                worker.status = "online"
                pending_events.append(self._worker_updated_event(worker))

            # Fencing check: ignore stale completions after cancel, failure, or lease reap.
            if (
                chunk is None
                or chapter is None
                or job is None
                or job.status in {"cancelled", "failed", "completed"}
                or chunk.status != "leased"
                or chunk.worker_id != worker_id
            ):
                session.commit()
                self._publish_events(pending_events)
                return False, []

            wav_path.parent.mkdir(parents=True, exist_ok=True)
            wav_path.write_bytes(wav_bytes)

            chunk.status = "completed"
            chunk.wav_path = rel_wav_path
            chunk.leased_at = None
            chunk.lease_expires_at = None

            chapter_chunks = list(
                session.scalars(
                    select(Chunk)
                    .where(Chunk.chapter_id == chapter_id)
                    .order_by(Chunk.chunk_index.asc())
                )
            )
            completed_in_chapter = sum(1 for c in chapter_chunks if c.status == "completed")
            chapter.completed_chunks = completed_in_chapter

            completed_in_job = sum(
                1
                for c in session.scalars(select(Chunk).where(Chunk.job_id == job_id))
                if c.status == "completed"
            )
            job.completed_chunks = completed_in_job
            job.updated_at = now

            chapter_ready = (
                chapter.status != "assembled"
                and completed_in_chapter == chapter.total_chunks
                and chapter.total_chunks > 0
            )
            ordered_wavs: list[Path] = []
            if chapter_ready:
                job.status = "assembling"
                ordered_wavs = [
                    self._data_dir / c.wav_path for c in chapter_chunks if c.wav_path is not None
                ]

            session.flush()
            snapshot = build_job_progress_snapshot(session, job_id)
            if snapshot is not None:
                pending_events.append(("job.progress", snapshot.to_progress_payload()))
            session.commit()

        self._publish_events(pending_events)
        return chapter_ready, ordered_wavs

    async def _run_assembly(self, assembly: PendingAssembly) -> None:
        lock = self._get_chapter_lock(assembly.chapter_id)
        async with lock:
            # Guard against duplicate assembly or recently cancelled jobs
            with self._session_factory() as session:
                chapter = session.get(Chapter, assembly.chapter_id)
                job = session.get(Job, assembly.job_id)
                if (
                    chapter is None
                    or chapter.status == "assembled"
                    or job is None
                    or job.status in {"cancelled", "failed", "completed"}
                ):
                    return

            library_job_dir = (
                self._data_dir
                / "library"
                / assembly.job_category
                / f"{assembly.job_slug}_{assembly.job_id[:8]}"
            )
            flac_path = library_job_dir / "chapters" / f"chapter_{assembly.chapter_index:03d}.flac"

            try:
                duration_seconds = await assemble_chapter(
                    chunk_wav_paths=assembly.ordered_wavs,
                    output_flac_path=flac_path,
                    cleanup_dir=assembly.work_ch_dir,
                )
            except AssemblyError as exc:
                now = datetime.now(UTC)
                tasks_to_cancel: list[tuple[str, str]] = []
                pending_events: list[tuple[str, dict[str, object]]] = []
                with self._session_factory() as session:
                    chapter = session.get(Chapter, assembly.chapter_id)
                    job = session.get(Job, assembly.job_id)
                    if chapter is not None:
                        chapter.status = "failed"
                    if job is not None and job.status != "cancelled":
                        job.status = "failed"
                        job.error_message = (
                            f"Chapter {assembly.chapter_index} assembly failed: {exc}"
                        )
                        job.updated_at = now
                        tasks_to_cancel, worker_events = self._release_job_leased_chunks(
                            session, job.id
                        )
                        pending_events.extend(worker_events)
                        session.flush()
                        snapshot = build_job_progress_snapshot(session, job.id)
                        if snapshot is not None:
                            pending_events.append(("job.failed", snapshot.to_failed_payload()))
                    session.commit()
                self._cancel_in_flight_tasks(tasks_to_cancel)
                self._publish_events(pending_events)
                return

            rel_flac_path = str(flac_path.relative_to(self._data_dir))
            now = datetime.now(UTC)
            all_done = False
            pending_events = []

            with self._session_factory() as session:
                chapter = session.get(Chapter, assembly.chapter_id)
                job = session.get(Job, assembly.job_id)
                if chapter is None or job is None:
                    return

                chapter.status = "assembled"
                chapter.master_path = rel_flac_path
                chapter.duration_seconds = duration_seconds

                chapters = list(
                    session.scalars(
                        select(Chapter)
                        .where(Chapter.job_id == assembly.job_id)
                        .order_by(Chapter.chapter_index.asc())
                    )
                )
                assembled_count = sum(1 for ch in chapters if ch.status == "assembled")
                job.completed_chapters = assembled_count
                job.updated_at = now

                if job.status not in {"cancelled", "failed"}:
                    if assembled_count == job.total_chapters and job.total_chapters > 0:
                        total_duration = sum(ch.duration_seconds or 0.0 for ch in chapters)
                        job.status = "completed"
                        job.duration_seconds = round(total_duration, 3)
                        job.completed_at = now
                        all_done = True
                    elif job.status == "assembling":
                        job.status = "processing"

                session.flush()
                snapshot = build_job_progress_snapshot(session, job.id)
                if snapshot is not None:
                    pending_events.append(("job.progress", snapshot.to_progress_payload()))
                    if all_done:
                        pending_events.append(("job.completed", snapshot.to_completed_payload()))

                session.commit()

            self._publish_events(pending_events)

            if all_done:
                work_job_dir = self._data_dir / "work" / assembly.job_id
                with contextlib.suppress(OSError):
                    if work_job_dir.exists() and not any(work_job_dir.iterdir()):
                        work_job_dir.rmdir()
        self._chapter_assembly_locks.pop(assembly.chapter_id, None)

    def _handle_chunk_failure(
        self,
        *,
        job_id: str,
        chapter_id: str,
        chunk_id: str,
        worker_id: str,
        error: WorkerSynthesisError,
    ) -> None:
        now = datetime.now(UTC)
        tasks_to_cancel: list[tuple[str, str]] = []
        pending_events: list[tuple[str, dict[str, object]]] = []
        with self._session_factory() as session:
            chunk = session.get(Chunk, chunk_id)
            chapter = session.get(Chapter, chapter_id)
            job = session.get(Job, job_id)
            worker = session.get(Worker, worker_id)

            # Fencing check: verify lease ownership before mutating worker status or retry counts.
            if (
                chunk is None
                or job is None
                or job.status in TERMINAL_JOB_STATUSES
                or chunk.status != "leased"
                or chunk.worker_id != worker_id
            ):
                return

            if worker is not None:
                prev_worker_status = worker.status
                if error.transport_error:
                    worker.status = "offline"
                elif error.status_code == 503:
                    # Leave worker busy so WorkerMonitor restores it on the next healthy /health
                    # probe, preventing rapid retry burn against an overloaded node.
                    pass
                elif worker.status == "busy":
                    worker.status = "online"
                if worker.status != prev_worker_status:
                    pending_events.append(self._worker_updated_event(worker))

            chunk.retry_count += 1
            chunk.leased_at = None
            chunk.lease_expires_at = None

            job_failed = False
            if not error.retryable or chunk.retry_count >= self._max_retries:
                chunk.status = "failed"
                if chapter is not None:
                    chapter.status = "failed"
                job.status = "failed"
                job_failed = True
                ch_num = chapter.chapter_index if chapter is not None else "?"
                job.error_message = (
                    f"Chunk {chunk.chunk_index} in chapter {ch_num} failed after "
                    f"{chunk.retry_count} attempts: {error}"
                )
                tasks_to_cancel, worker_events = self._release_job_leased_chunks(
                    session,
                    job.id,
                    exclude_chunk_id=chunk.id,
                )
                pending_events.extend(worker_events)
            else:
                chunk.status = "pending"
                chunk.worker_id = None

            job.updated_at = now
            session.flush()
            snapshot = build_job_progress_snapshot(session, job.id)
            if snapshot is not None:
                if job_failed:
                    pending_events.append(("job.failed", snapshot.to_failed_payload()))
                else:
                    pending_events.append(("job.progress", snapshot.to_progress_payload()))
            session.commit()

        self._cancel_in_flight_tasks(tasks_to_cancel)
        self._publish_events(pending_events)


# Backward-compatible alias for existing imports
DedicatedDispatcher = HybridDispatcher
