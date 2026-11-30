from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from homeros_hub.db.models import Chapter, Chunk, Job, Worker
from homeros_hub.orchestration.assembler import AssemblyError, assemble_chapter
from homeros_hub.workers.client import WorkerClient, WorkerSynthesisError

logger = logging.getLogger(__name__)


def _parse_worker_voices(voices_json: str) -> list[dict[str, object]]:
    try:
        raw = json.loads(voices_json)
    except json.JSONDecodeError:
        return []
    return raw if isinstance(raw, list) else []


def _find_matching_voice_lang(
    worker: Worker,
    *,
    engine: str,
    voice_id: str,
    voice_hash: str,
) -> str | None:
    if worker.engine != engine:
        return None
    for voice in _parse_worker_voices(worker.voices_json):
        if (
            isinstance(voice, dict)
            and voice.get("id") == voice_id
            and voice.get("voice_hash") == voice_hash
        ):
            lang = voice.get("lang")
            return str(lang) if lang else "en-us"
    return None


class DedicatedDispatcher:
    """Sequential single-worker dispatcher for `dedicated` mode jobs (T-04)."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        worker_client: WorkerClient,
        data_dir: Path,
        poll_interval_seconds: float = 0.5,
        lease_seconds: int = 90,
        max_retries: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self._worker_client = worker_client
        self._data_dir = data_dir.resolve()
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._max_retries = max_retries
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

    def notify(self) -> None:
        self._wake_event.set()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                did_work = await self.dispatch_once()
            except Exception:
                logger.exception("Unexpected error in dedicated dispatcher loop.")
                did_work = False

            if did_work:
                continue

            self._wake_event.clear()
            try:
                await asyncio.wait_for(
                    self._wake_event.wait(),
                    timeout=self._poll_interval_seconds,
                )
            except TimeoutError:
                continue

    def _lease_next_dedicated_chunk(self) -> dict[str, object] | None:
        now = datetime.now(UTC)
        with self._session_factory() as session:
            jobs = list(
                session.scalars(
                    select(Job)
                    .where(
                        Job.execution_mode == "dedicated",
                        Job.status.in_(("queued", "processing")),
                    )
                    .order_by(Job.created_at.asc())
                )
            )

            for job in jobs:
                worker, lang = self._resolve_dedicated_worker(session, job)
                if worker is None or lang is None:
                    continue

                row = session.execute(
                    select(Chunk, Chapter)
                    .join(Chapter, Chunk.chapter_id == Chapter.id)
                    .where(
                        Chunk.job_id == job.id,
                        Chunk.status == "pending",
                    )
                    .order_by(Chapter.chapter_index.asc(), Chunk.chunk_index.asc())
                    .limit(1)
                ).first()

                if row is None:
                    continue

                chunk, chapter = row
                if job.target_worker_id is None:
                    job.target_worker_id = worker.id
                if job.status == "queued":
                    job.status = "processing"
                job.updated_at = now

                if chapter.status == "pending":
                    chapter.status = "processing"

                chunk.status = "leased"
                chunk.worker_id = worker.id
                chunk.leased_at = now
                chunk.lease_expires_at = now + timedelta(seconds=self._lease_seconds)

                worker.status = "busy"
                session.commit()

                return {
                    "job_id": job.id,
                    "job_slug": job.slug,
                    "job_category": job.category,
                    "chapter_id": chapter.id,
                    "chapter_index": chapter.chapter_index,
                    "chunk_id": chunk.id,
                    "chunk_index": chunk.chunk_index,
                    "text": chunk.text,
                    "voice_id": job.voice_id,
                    "voice_hash": job.voice_hash,
                    "lang": lang,
                    "speed": job.speed,
                    "worker_id": worker.id,
                    "worker_base_url": worker.base_url,
                }

        return None

    def _resolve_dedicated_worker(
        self,
        session: Session,
        job: Job,
    ) -> tuple[Worker | None, str | None]:
        if job.target_worker_id is not None:
            worker = session.get(Worker, job.target_worker_id)
            if worker is None or worker.status != "online":
                return None, None
            lang = _find_matching_voice_lang(
                worker,
                engine=job.engine,
                voice_id=job.voice_id,
                voice_hash=job.voice_hash,
            )
            if lang is None:
                return None, None
            return worker, lang

        online_workers = list(
            session.scalars(
                select(Worker)
                .where(Worker.status == "online")
                .order_by(Worker.is_local.desc(), Worker.created_at.asc())
            )
        )
        for worker in online_workers:
            lang = _find_matching_voice_lang(
                worker,
                engine=job.engine,
                voice_id=job.voice_id,
                voice_hash=job.voice_hash,
            )
            if lang is not None:
                return worker, lang

        return None, None

    async def dispatch_once(self) -> bool:
        leased = self._lease_next_dedicated_chunk()
        if leased is None:
            return False

        job_id = str(leased["job_id"])
        job_slug = str(leased["job_slug"])
        job_category = str(leased["job_category"])
        chapter_id = str(leased["chapter_id"])
        chapter_index = int(leased["chapter_index"])  # type: ignore[arg-type]
        chunk_id = str(leased["chunk_id"])
        chunk_index = int(leased["chunk_index"])  # type: ignore[arg-type]
        worker_id = str(leased["worker_id"])

        try:
            synth = await self._worker_client.synthesize(
                str(leased["worker_base_url"]),
                text=str(leased["text"]),
                voice_id=str(leased["voice_id"]),
                voice_hash=str(leased["voice_hash"]),
                lang=str(leased["lang"]),
                speed=float(leased["speed"]),  # type: ignore[arg-type]
            )
        except WorkerSynthesisError as exc:
            self._handle_chunk_failure(
                job_id=job_id,
                chapter_id=chapter_id,
                chunk_id=chunk_id,
                worker_id=worker_id,
                error=exc,
            )
            return True

        work_ch_dir = self._data_dir / "work" / job_id / f"ch_{chapter_index:03d}"
        work_ch_dir.mkdir(parents=True, exist_ok=True)
        wav_path = work_ch_dir / f"chunk_{chunk_index:04d}.wav"
        wav_path.write_bytes(synth.wav_bytes)
        rel_wav_path = str(wav_path.relative_to(self._data_dir))

        chapter_ready, ordered_wavs = self._mark_chunk_completed(
            job_id=job_id,
            chapter_id=chapter_id,
            chunk_id=chunk_id,
            worker_id=worker_id,
            rel_wav_path=rel_wav_path,
        )

        if chapter_ready:
            await self._assemble_completed_chapter(
                job_id=job_id,
                job_slug=job_slug,
                job_category=job_category,
                chapter_id=chapter_id,
                chapter_index=chapter_index,
                ordered_wavs=ordered_wavs,
                work_ch_dir=work_ch_dir,
            )

        return True

    def _mark_chunk_completed(
        self,
        *,
        job_id: str,
        chapter_id: str,
        chunk_id: str,
        worker_id: str,
        rel_wav_path: str,
    ) -> tuple[bool, list[Path]]:
        now = datetime.now(UTC)
        with self._session_factory() as session:
            chunk = session.get(Chunk, chunk_id)
            chapter = session.get(Chapter, chapter_id)
            job = session.get(Job, job_id)
            worker = session.get(Worker, worker_id)

            if worker is not None and worker.status == "busy":
                worker.status = "online"

            if chunk is None or chapter is None or job is None:
                session.commit()
                return False, []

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
                completed_in_chapter == chapter.total_chunks and chapter.total_chunks > 0
            )
            ordered_wavs: list[Path] = []
            if chapter_ready:
                job.status = "assembling"
                ordered_wavs = [
                    self._data_dir / c.wav_path
                    for c in chapter_chunks
                    if c.wav_path is not None
                ]

            session.commit()
            return chapter_ready, ordered_wavs

    async def _assemble_completed_chapter(
        self,
        *,
        job_id: str,
        job_slug: str,
        job_category: str,
        chapter_id: str,
        chapter_index: int,
        ordered_wavs: list[Path],
        work_ch_dir: Path,
    ) -> None:
        library_job_dir = (
            self._data_dir / "library" / job_category / f"{job_slug}_{job_id[:8]}"
        )
        flac_path = library_job_dir / "chapters" / f"chapter_{chapter_index:03d}.flac"

        try:
            duration_seconds = await assemble_chapter(
                chunk_wav_paths=ordered_wavs,
                output_flac_path=flac_path,
                cleanup_dir=work_ch_dir,
            )
        except AssemblyError as exc:
            now = datetime.now(UTC)
            with self._session_factory() as session:
                chapter = session.get(Chapter, chapter_id)
                job = session.get(Job, job_id)
                if chapter is not None:
                    chapter.status = "failed"
                if job is not None:
                    job.status = "failed"
                    job.error_message = f"Chapter {chapter_index} assembly failed: {exc}"
                    job.updated_at = now
                session.commit()
            return

        rel_flac_path = str(flac_path.relative_to(self._data_dir))
        now = datetime.now(UTC)
        all_done = False

        with self._session_factory() as session:
            chapter = session.get(Chapter, chapter_id)
            job = session.get(Job, job_id)
            if chapter is None or job is None:
                return

            chapter.status = "assembled"
            chapter.master_path = rel_flac_path
            chapter.duration_seconds = duration_seconds

            chapters = list(
                session.scalars(
                    select(Chapter)
                    .where(Chapter.job_id == job_id)
                    .order_by(Chapter.chapter_index.asc())
                )
            )
            assembled_count = sum(1 for ch in chapters if ch.status == "assembled")
            job.completed_chapters = assembled_count
            job.updated_at = now

            if assembled_count == job.total_chapters and job.total_chapters > 0:
                total_duration = sum(ch.duration_seconds or 0.0 for ch in chapters)
                job.status = "completed"
                job.duration_seconds = round(total_duration, 3)
                job.completed_at = now
                all_done = True
            else:
                job.status = "processing"

            session.commit()

        if all_done:
            work_job_dir = self._data_dir / "work" / job_id
            with contextlib.suppress(OSError):
                if work_job_dir.exists() and not any(work_job_dir.iterdir()):
                    work_job_dir.rmdir()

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
        with self._session_factory() as session:
            chunk = session.get(Chunk, chunk_id)
            chapter = session.get(Chapter, chapter_id)
            job = session.get(Job, job_id)
            worker = session.get(Worker, worker_id)

            if worker is not None:
                worker.status = "offline" if error.transport_error else "online"

            if chunk is None or job is None:
                session.commit()
                return

            chunk.retry_count += 1
            chunk.leased_at = None
            chunk.lease_expires_at = None

            if not error.retryable or chunk.retry_count >= self._max_retries:
                chunk.status = "failed"
                if chapter is not None:
                    chapter.status = "failed"
                job.status = "failed"
                job.error_message = str(error)
            else:
                chunk.status = "pending"
                chunk.worker_id = None

            job.updated_at = now
            session.commit()
