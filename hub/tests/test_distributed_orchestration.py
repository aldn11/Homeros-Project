from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from homeros_hub.config import HubSettings
from homeros_hub.db.engine import Base, create_db_engine, create_session_factory
from homeros_hub.db.models import Chapter, Chunk, Job, Worker
from homeros_hub.main import create_app
from homeros_hub.orchestration import assembler as assembler_mod
from homeros_hub.orchestration import dispatcher as dispatcher_mod
from homeros_hub.orchestration.dispatcher import HybridDispatcher, PendingAssembly
from homeros_hub.workers.client import SynthesisResponse, WorkerClient, WorkerSynthesisError
from homeros_hub.workers.monitor import WorkerMonitor
from homeros_worker.engines.base import VoiceInfo
from homeros_worker.engines.mock import MockEngine
from homeros_worker.main import create_app as create_worker_app


class RoutingMockTransport(httpx.AsyncBaseTransport):
    """Routes requests by hostname to distinct in-process Mock Worker ASGI apps."""

    def __init__(
        self,
        host_apps: dict[str, httpx.AsyncBaseTransport],
        *,
        on_synthesize=None,
    ) -> None:
        self._host_apps = host_apps
        self._on_synthesize = on_synthesize
        self.synth_calls: list[tuple[str, dict[str, object]]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        transport = self._host_apps.get(host)
        if transport is None:
            raise httpx.ConnectError(f"Unknown host {host}", request=request)

        if request.url.path == "/v1/synthesize":
            payload = json.loads(request.content.decode("utf-8"))
            self.synth_calls.append((host, payload))
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                if self._on_synthesize is not None:
                    override = await self._on_synthesize(host, payload, request)
                    if override is not None:
                        return override
                return await transport.handle_async_request(request)
            finally:
                self.in_flight -= 1

        return await transport.handle_async_request(request)


class CustomHashMockEngine(MockEngine):
    """MockEngine variant with a configurable voice_hash for hash-guard tests."""

    def __init__(self, *, voice_hash: str) -> None:
        super().__init__()
        self._voice_hash = voice_hash

    def list_voices(self) -> list[VoiceInfo]:
        return [
            VoiceInfo(
                id="af_heart",
                name="Mock Voice (Heart)",
                lang="en-us",
                voice_hash=self._voice_hash,
                is_custom=False,
            )
        ]


def _wait_for_job_terminal(
    client: TestClient,
    job_id: str,
    *,
    timeout: float = 15.0,
    terminal_statuses: set[str] | None = None,
) -> dict[str, object]:
    targets = terminal_statuses or {"completed", "failed", "cancelled"}
    deadline = time.monotonic() + timeout
    detail: dict[str, object] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/jobs/{job_id}")
        assert res.status_code == 200
        detail = res.json()
        if detail["status"] in targets:
            return detail
        time.sleep(0.03)
    raise AssertionError(f"Timed out waiting for job {job_id} to reach {targets}; last={detail}")


def test_distributed_concurrent_dispatch_and_mid_job_lease_failover(tmp_path: Path) -> None:
    worker_a_app = create_worker_app(engine=MockEngine())
    worker_b_app = create_worker_app(engine=MockEngine())

    worker_a_calls = 0
    both_running_event = asyncio.Event()
    in_synth_hosts: set[str] = set()
    stall_released = asyncio.Event()

    async def on_synthesize(host: str, payload: dict[str, object], request: httpx.Request):
        nonlocal worker_a_calls
        in_synth_hosts.add(host)
        if len(in_synth_hosts) >= 2:
            both_running_event.set()

        if host == "worker-a.local":
            worker_a_calls += 1
            if worker_a_calls == 1:
                # Hold briefly so worker-b is confirmed running concurrently
                try:
                    await asyncio.wait_for(both_running_event.wait(), timeout=2.0)
                except TimeoutError:
                    pass
                return None
            # On 2nd chunk, Worker A stalls silently past lease expiry to test lease reaper!
            try:
                await asyncio.wait_for(stall_released.wait(), timeout=10.0)
            except TimeoutError:
                pass
            return None

        # Worker B sleeps slightly so both workers overlap on initial chunks
        await asyncio.sleep(0.05)
        return None

    transport = RoutingMockTransport(
        {
            "worker-a.local": httpx.ASGITransport(app=worker_a_app),
            "worker-b.local": httpx.ASGITransport(app=worker_b_app),
        },
        on_synthesize=on_synthesize,
    )
    worker_client = WorkerClient(transport=transport, synthesize_timeout_seconds=15.0)

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.02,
        chunk_lease_seconds=1,
        lease_reaper_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    # Generate 6 distinct chunks across 2 chapters
    paragraphs = [
        f"Sentence {i}. " + ("Odysseus sailed steadily across the wine-dark sea toward home. " * 4)
        for i in range(1, 7)
    ]
    markdown_content = (
        "# Chapter One\n\n"
        + "\n\n".join(paragraphs[:3])
        + "\n\n# Chapter Two\n\n"
        + "\n\n".join(paragraphs[3:])
    ).encode("utf-8")

    try:
        with TestClient(app) as client:
            reg_a = client.post(
                "/api/v1/workers",
                json={"name": "Worker A", "base_url": "http://worker-a.local:8880"},
            )
            reg_b = client.post(
                "/api/v1/workers",
                json={"name": "Worker B", "base_url": "http://worker-b.local:8880"},
            )
            assert reg_a.status_code == 201
            assert reg_b.status_code == 201

            voices = client.get("/api/v1/voices").json()
            assert len(voices) >= 1
            voice = voices[0]
            assert voice["worker_count"] == 2

            create_res = client.post(
                "/api/v1/jobs",
                files={"file": ("distributed_story.md", markdown_content, "text/markdown")},
                data={
                    "title": "Distributed Story",
                    "category": "books",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "distributed",
                },
            )
            assert create_res.status_code == 201
            job = create_res.json()
            job_id = job["id"]
            assert job["execution_mode"] == "distributed"
            assert job["target_worker_id"] is None
            assert job["total_chunks"] >= 4

            detail = _wait_for_job_terminal(client, job_id, timeout=15.0)
            assert detail["status"] == "completed", f"Unexpected detail: {detail}"
            assert detail["completed_chapters"] == 2
            assert detail["completed_chunks"] == detail["total_chunks"]

            # Prove concurrent execution across both workers
            assert transport.max_in_flight >= 2
            hosts_used = {host for host, _ in transport.synth_calls}
            assert hosts_used == {"worker-a.local", "worker-b.local"}

            # Verify lease expiry incremented retry_count on the reaped chunk
            with app.state.session_factory() as session:
                chunks = list(session.scalars(select(Chunk).where(Chunk.job_id == job_id)))
                assert all(c.status == "completed" for c in chunks)
                assert any(c.retry_count >= 1 for c in chunks)

            # Verify FLAC outputs exist and work dir cleaned up
            lib_dir = (
                tmp_path / "library" / "books" / f"distributed-story_{job_id[:8]}" / "chapters"
            )
            assert (lib_dir / "chapter_001.flac").exists()
            assert (lib_dir / "chapter_002.flac").exists()
            assert not (tmp_path / "work" / job_id / "ch_001").exists()
            assert not (tmp_path / "work" / job_id / "ch_002").exists()
    finally:
        stall_released.set()
        app.state.engine.dispose()


def test_distributed_voice_hash_guard_excludes_mismatched_worker(tmp_path: Path) -> None:
    good_hash = "sha256_matching_voice_hash_0001"
    bad_hash = "sha256_mismatched_voice_hash_9999"

    good_worker_app = create_worker_app(engine=CustomHashMockEngine(voice_hash=good_hash))
    bad_worker_app = create_worker_app(engine=CustomHashMockEngine(voice_hash=bad_hash))

    transport = RoutingMockTransport(
        {
            "good-worker.local": httpx.ASGITransport(app=good_worker_app),
            "bad-worker.local": httpx.ASGITransport(app=bad_worker_app),
        }
    )
    worker_client = WorkerClient(transport=transport)

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.02,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    text_body = "\n\n".join(
        f"Paragraph {i}. " + ("The hash guard protects voice consistency across nodes. " * 4)
        for i in range(1, 5)
    ).encode("utf-8")

    try:
        with TestClient(app) as client:
            r1 = client.post(
                "/api/v1/workers",
                json={"name": "Good Node", "base_url": "http://good-worker.local:8880"},
            )
            r2 = client.post(
                "/api/v1/workers",
                json={"name": "Mismatched Node", "base_url": "http://bad-worker.local:8880"},
            )
            assert r1.status_code == 201
            assert r2.status_code == 201
            bad_worker_id = r2.json()["id"]

            create_res = client.post(
                "/api/v1/jobs",
                files={"file": ("hash_guard.txt", text_body, "text/plain")},
                data={
                    "title": "Hash Guard Test",
                    "category": "articles",
                    "engine": "mock",
                    "voice_id": "af_heart",
                    "voice_hash": good_hash,
                    "execution_mode": "distributed",
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

            detail = _wait_for_job_terminal(client, job_id, timeout=10.0)
            assert detail["status"] == "completed"

            # Mismatched worker must receive ZERO synthesis calls
            bad_calls = [c for c in transport.synth_calls if c[0] == "bad-worker.local"]
            good_calls = [c for c in transport.synth_calls if c[0] == "good-worker.local"]
            assert len(bad_calls) == 0
            assert len(good_calls) == detail["total_chunks"]

            with app.state.session_factory() as session:
                chunks = list(session.scalars(select(Chunk).where(Chunk.job_id == job_id)))
                assert all(c.worker_id != bad_worker_id for c in chunks)
    finally:
        app.state.engine.dispose()


def test_lease_reaper_fails_chunk_and_job_after_max_retries(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    class DummyClient:
        async def synthesize(self, *args, **kwargs) -> SynthesisResponse:
            raise AssertionError("Should not synthesize in unit reaper test")

    try:
        with session_factory() as session:
            worker = Worker(
                name="Stalled Worker",
                base_url="http://stalled.local:8880",
                status="busy",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            session.add(worker)
            session.flush()

            job = Job(
                title="Reaper Test",
                slug="reaper-test",
                category="books",
                source_filename="reaper.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_1",
                execution_mode="distributed",
                status="processing",
                total_chapters=1,
                total_chunks=1,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(
                job_id=job.id,
                chapter_index=1,
                title="Chapter 1",
                status="processing",
                total_chunks=1,
            )
            session.add(chapter)
            session.flush()

            past = datetime.now(UTC) - timedelta(seconds=120)
            chunk = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=0,
                text="This chunk expires repeatedly.",
                status="leased",
                worker_id=worker.id,
                leased_at=past - timedelta(seconds=90),
                lease_expires_at=past,
                retry_count=0,
            )
            session.add(chunk)
            session.commit()
            job_id = job.id
            chunk_id = chunk.id
            worker_id = worker.id

        dispatcher = HybridDispatcher(
            session_factory=session_factory,
            worker_client=DummyClient(),  # type: ignore[arg-type]
            data_dir=tmp_path,
            lease_seconds=90,
            max_retries=3,
        )

        # Attempt 1 -> pending (retry_count = 1)
        assert dispatcher.reap_expired_leases() == 1
        with session_factory() as session:
            c = session.get(Chunk, chunk_id)
            j = session.get(Job, job_id)
            assert c is not None and j is not None
            assert c.status == "pending"
            assert c.retry_count == 1
            assert c.worker_id is None
            assert j.status == "processing"

            # Re-simulate expired lease #2
            c.status = "leased"
            c.worker_id = worker_id
            c.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            session.commit()

        # Attempt 2 -> pending (retry_count = 2)
        assert dispatcher.reap_expired_leases() == 1
        with session_factory() as session:
            c = session.get(Chunk, chunk_id)
            j = session.get(Job, job_id)
            assert c is not None and j is not None
            assert c.status == "pending"
            assert c.retry_count == 2
            assert j.status == "processing"

            # Re-simulate expired lease #3
            c.status = "leased"
            c.worker_id = worker_id
            c.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            session.commit()

        # Attempt 3 -> failed (retry_count = 3 == max_retries)
        assert dispatcher.reap_expired_leases() == 1
        with session_factory() as session:
            c = session.get(Chunk, chunk_id)
            j = session.get(Job, job_id)
            assert c is not None and j is not None
            assert c.status == "failed"
            assert c.retry_count == 3
            assert j.status == "failed"
            assert j.error_message is not None and "failed" in j.error_message.lower()
    finally:
        engine.dispose()


def test_hub_restart_recovery_skips_completed_chunks_and_chapters(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    transport = RoutingMockTransport(
        {"worker-1.local": httpx.ASGITransport(app=worker_app)}
    )
    worker_client = WorkerClient(transport=transport)

    # Phase 1: Boot Hub with dispatcher disabled to create a 2-chapter job cleanly
    settings_boot1 = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app1 = create_app(settings=settings_boot1, worker_client=worker_client)

    markdown_content = (
        b"# Chapter One\n\n"
        b"First chapter text that will already be assembled before the Hub crashes.\n\n"
        b"# Chapter Two\n\n"
        + (
            "Second chapter sentence one with plenty of words for the chunker to split cleanly. "
            * 5
            + "\n\n"
            + "Second chapter sentence two with plenty of words for another separate chunk here. "
            * 5
        ).encode("utf-8")
    )

    try:
        with TestClient(app1) as client1:
            reg = client1.post(
                "/api/v1/workers",
                json={"name": "Node 1", "base_url": "http://worker-1.local:8880"},
            )
            assert reg.status_code == 201
            worker_id = reg.json()["id"]
            voice = client1.get("/api/v1/voices").json()[0]

            create_res = client1.post(
                "/api/v1/jobs",
                files={"file": ("crash_book.md", markdown_content, "text/markdown")},
                data={
                    "title": "Crash Recovery Book",
                    "category": "books",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "distributed",
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

        # Run just enough chunks to finish Chapter 1 (assembled) AND 1 chunk of Chapter 2
        d1 = app1.state.dispatcher
        # Dispatch chunk-by-chunk until chapter 1 is assembled and chapter 2 has 1 completed chunk
        with app1.state.session_factory() as session:
            ch1 = session.scalar(
                select(Chapter).where(Chapter.job_id == job_id, Chapter.chapter_index == 1)
            )
            ch2 = session.scalar(
                select(Chapter).where(Chapter.job_id == job_id, Chapter.chapter_index == 2)
            )
            assert ch1 is not None and ch2 is not None
            ch1_chunks = ch1.total_chunks
            ch2_total = ch2.total_chunks
            assert ch2_total >= 2

        for _ in range(ch1_chunks + 1):
            assert asyncio.run(d1.dispatch_once()) is True

        # Verify Chapter 1 is assembled and Chapter 2 has 1 completed + >=1 pending
        with app1.state.session_factory() as session:
            ch1 = session.scalar(
                select(Chapter).where(Chapter.job_id == job_id, Chapter.chapter_index == 1)
            )
            ch2 = session.scalar(
                select(Chapter).where(Chapter.job_id == job_id, Chapter.chapter_index == 2)
            )
            assert ch1 is not None and ch1.status == "assembled"
            assert ch2 is not None and ch2.status == "processing"
            assert ch2.completed_chunks == 1

            # Simulate a mid-flight Hub crash: mark next pending chunk as stale 'leased'
            # and mark worker as 'busy'
            pending_chunk = session.scalar(
                select(Chunk)
                .where(Chunk.chapter_id == ch2.id, Chunk.status == "pending")
                .order_by(Chunk.chunk_index.asc())
                .limit(1)
            )
            assert pending_chunk is not None
            pending_chunk.status = "leased"
            pending_chunk.worker_id = worker_id
            pending_chunk.leased_at = datetime.now(UTC)
            pending_chunk.lease_expires_at = datetime.now(UTC) + timedelta(seconds=90)
            worker = session.get(Worker, worker_id)
            assert worker is not None
            worker.status = "busy"
            session.commit()

            remaining_chunks_before_restart = ch2_total - 1
    finally:
        app1.state.engine.dispose()

    # Reset synth call counter before simulating Hub reboot!
    transport.synth_calls.clear()

    # Phase 2: Boot a brand-new Hub against the same DB & data_dir
    settings_boot2 = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.02,
    )
    app2 = create_app(settings=settings_boot2, worker_client=worker_client)

    try:
        with TestClient(app2) as client2:
            detail = _wait_for_job_terminal(client2, job_id, timeout=15.0)
            assert detail["status"] == "completed", f"Unexpected detail: {detail}"
            assert detail["completed_chapters"] == 2
            assert detail["completed_chunks"] == detail["total_chunks"]

            # Must ONLY synthesize the remaining unfinished chunks (zero re-synthesis!)
            assert len(transport.synth_calls) == remaining_chunks_before_restart
    finally:
        app2.state.engine.dispose()


def test_hub_restart_recovery_resumes_assembling_job_without_resynthesis(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    transport = RoutingMockTransport(
        {"worker-1.local": httpx.ASGITransport(app=worker_app)}
    )
    worker_client = WorkerClient(transport=transport)

    settings1 = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app1 = create_app(settings=settings1, worker_client=worker_client)

    try:
        with TestClient(app1) as client1:
            reg = client1.post(
                "/api/v1/workers",
                json={"name": "Node 1", "base_url": "http://worker-1.local:8880"},
            )
            assert reg.status_code == 201
            voice = client1.get("/api/v1/voices").json()[0]

            create_res = client1.post(
                "/api/v1/jobs",
                files={
                    "file": (
                        "assembling_crash.txt",
                        b"Single chapter ready to assemble right when Hub restarts.",
                        "text/plain",
                    )
                },
                data={
                    "title": "Assembling Crash",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "dedicated",
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

        # Synthesize the chunk WAV directly onto disk and set job.status='assembling'
        with app1.state.session_factory() as session:
            job = session.get(Job, job_id)
            chapter = session.scalar(select(Chapter).where(Chapter.job_id == job_id))
            chunk = session.scalar(select(Chunk).where(Chunk.job_id == job_id))
            assert job is not None and chapter is not None and chunk is not None

            synth_res = asyncio.run(
                worker_client.synthesize(
                    "http://worker-1.local:8880",
                    text=chunk.text,
                    voice_id=job.voice_id,
                    voice_hash=job.voice_hash,
                )
            )
            ch_dir = tmp_path / "work" / job_id / "ch_001"
            ch_dir.mkdir(parents=True, exist_ok=True)
            wav_file = ch_dir / "chunk_0000.wav"
            wav_file.write_bytes(synth_res.wav_bytes)

            chunk.status = "completed"
            chunk.wav_path = str(wav_file.relative_to(tmp_path))
            chapter.completed_chunks = 1
            chapter.status = "processing"
            job.completed_chunks = 1
            job.status = "assembling"
            session.commit()
    finally:
        app1.state.engine.dispose()

    transport.synth_calls.clear()

    settings2 = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.02,
    )
    app2 = create_app(settings=settings2, worker_client=worker_client)

    try:
        with TestClient(app2) as client2:
            detail = _wait_for_job_terminal(client2, job_id, timeout=10.0)
            assert detail["status"] == "completed"
            assert detail["completed_chapters"] == 1
            # Zero synthesis calls should occur; only chapter assembly runs
            assert len(transport.synth_calls) == 0
    finally:
        app2.state.engine.dispose()


def test_cancel_and_retry_preserve_completed_chunks_and_resume_cleanly(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    fail_mode = {"fail": False}

    async def on_synthesize(host: str, payload: dict[str, object], request: httpx.Request):
        if fail_mode["fail"]:
            return httpx.Response(500, text="Injected worker failure")
        return None

    transport = RoutingMockTransport(
        {"worker-1.local": httpx.ASGITransport(app=worker_app)},
        on_synthesize=on_synthesize,
    )
    worker_client = WorkerClient(transport=transport)

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
        chunk_max_retries=3,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    markdown_content = (
        "# Chapter One\n\n"
        + ("First chapter text with enough sentences to produce a single clean chunk. " * 2)
        + "\n\n# Chapter Two\n\n"
        + ("Second chapter paragraph alpha with distinct narration content to convert. " * 5)
        + "\n\n"
        + ("Second chapter paragraph beta with more narration content for another chunk. " * 5)
    ).encode("utf-8")

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/workers",
                json={"name": "Node 1", "base_url": "http://worker-1.local:8880"},
            )
            assert reg.status_code == 201
            voice = client.get("/api/v1/voices").json()[0]

            create_res = client.post(
                "/api/v1/jobs",
                files={"file": ("cancel_retry.md", markdown_content, "text/markdown")},
                data={
                    "title": "Cancel Retry Story",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "distributed",
                },
            )
            assert create_res.status_code == 201
            job = create_res.json()
            job_id = job["id"]
            total_chunks = job["total_chunks"]
            assert total_chunks >= 3

            dispatcher = app.state.dispatcher

            # 1. Process first chunk (completes Chapter 1 and assembles it)
            assert asyncio.run(dispatcher.dispatch_once()) is True
            detail = client.get(f"/api/v1/jobs/{job_id}").json()
            assert detail["completed_chunks"] == 1
            assert detail["completed_chapters"] == 1

            # 2. Cancel the job mid-flight
            cancel_res = client.post(f"/api/v1/jobs/{job_id}/cancel")
            assert cancel_res.status_code == 200
            cancelled_job = cancel_res.json()
            assert cancelled_job["status"] == "cancelled"
            assert cancelled_job["completed_chunks"] == 1
            assert cancelled_job["completed_chapters"] == 1

            # Dispatcher must NOT dispatch any chunks for a cancelled job
            calls_after_cancel = len(transport.synth_calls)
            assert asyncio.run(dispatcher.dispatch_once()) is False
            assert len(transport.synth_calls) == calls_after_cancel

            # 3. Retry the cancelled job -> preserves Chapter 1 and resumes Chapter 2
            retry_res = client.post(f"/api/v1/jobs/{job_id}/retry")
            assert retry_res.status_code == 200
            retried_job = retry_res.json()
            assert retried_job["status"] == "queued"
            assert retried_job["completed_chunks"] == 1
            assert retried_job["completed_chapters"] == 1

            # 4. Now inject 500 errors so the next chunk fails after max_retries=3
            fail_mode["fail"] = True
            for _ in range(3):
                assert asyncio.run(dispatcher.dispatch_once()) is True
            failed_detail = client.get(f"/api/v1/jobs/{job_id}").json()
            assert failed_detail["status"] == "failed"
            assert failed_detail["error_message"] is not None
            assert failed_detail["completed_chunks"] == 1
            assert failed_detail["completed_chapters"] == 1

            # 5. Fix worker and /retry the failed job -> finishes remaining chunks only
            fail_mode["fail"] = False
            calls_before_resume = len(transport.synth_calls)
            retry_failed_res = client.post(f"/api/v1/jobs/{job_id}/retry")
            assert retry_failed_res.status_code == 200
            assert retry_failed_res.json()["status"] == "queued"
            assert retry_failed_res.json()["error_message"] is None

            # Complete remaining chunks
            while asyncio.run(dispatcher.dispatch_once()):
                pass

            final_detail = client.get(f"/api/v1/jobs/{job_id}").json()
            assert final_detail["status"] == "completed"
            assert final_detail["completed_chapters"] == 2
            assert final_detail["completed_chunks"] == total_chunks
            # Resumed run must only synthesize the remaining (total_chunks - 1) chunks
            assert len(transport.synth_calls) - calls_before_resume == total_chunks - 1

            # 6. Guard checks: cannot cancel or retry a completed job; 404 on missing job
            assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 409
            assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 409
            assert client.post("/api/v1/jobs/nonexistent-id/cancel").status_code == 404
            assert client.post("/api/v1/jobs/nonexistent-id/retry").status_code == 404
    finally:
        app.state.engine.dispose()


def test_atomic_chunk_claiming_and_dedicated_worker_reservation(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    class DummyClient:
        async def synthesize(self, *args, **kwargs) -> SynthesisResponse:
            raise AssertionError("Should not be called during lease-only test")

    voices_json = json.dumps(
        [
            {
                "id": "af_heart",
                "name": "Heart",
                "lang": "en-us",
                "voice_hash": "hash_shared",
                "is_custom": False,
            }
        ]
    )

    try:
        with session_factory() as session:
            w1 = Worker(
                name="Worker 1",
                base_url="http://w1.local:8880",
                status="online",
                engine="mock",
                device_type="cpu",
                voices_json=voices_json,
            )
            w2 = Worker(
                name="Worker 2",
                base_url="http://w2.local:8880",
                status="online",
                engine="mock",
                device_type="cpu",
                voices_json=voices_json,
            )
            session.add_all([w1, w2])
            session.flush()

            # Dedicated job pinned to Worker 1 (with 1 pending chunk)
            ded_job = Job(
                title="Dedicated Job",
                slug="dedicated-job",
                category="books",
                source_filename="ded.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_shared",
                execution_mode="dedicated",
                target_worker_id=w1.id,
                status="queued",
                total_chapters=1,
                total_chunks=1,
            )
            # Distributed job with 2 pending chunks
            dist_job = Job(
                title="Distributed Job",
                slug="distributed-job",
                category="books",
                source_filename="dist.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_shared",
                execution_mode="distributed",
                target_worker_id=None,
                status="queued",
                total_chapters=1,
                total_chunks=2,
            )
            session.add_all([ded_job, dist_job])
            session.flush()

            ch_ded = Chapter(job_id=ded_job.id, chapter_index=1, title="D1", total_chunks=1)
            ch_dist = Chapter(job_id=dist_job.id, chapter_index=1, title="S1", total_chunks=2)
            session.add_all([ch_ded, ch_dist])
            session.flush()

            session.add_all(
                [
                    Chunk(job_id=ded_job.id, chapter_id=ch_ded.id, chunk_index=0, text="Ded 0"),
                    Chunk(job_id=dist_job.id, chapter_id=ch_dist.id, chunk_index=0, text="Dist 0"),
                    Chunk(job_id=dist_job.id, chapter_id=ch_dist.id, chunk_index=1, text="Dist 1"),
                ]
            )
            session.commit()
            w1_id, w2_id = w1.id, w2.id
            ded_job_id, dist_job_id = ded_job.id, dist_job.id

        d1 = HybridDispatcher(
            session_factory=session_factory,
            worker_client=DummyClient(),  # type: ignore[arg-type]
            data_dir=tmp_path,
        )
        d2 = HybridDispatcher(
            session_factory=session_factory,
            worker_client=DummyClient(),  # type: ignore[arg-type]
            data_dir=tmp_path,
        )

        # First lease pass: w1 gets ded_job chunk, w2 gets dist_job chunk 0 (no overlap!)
        leased_1 = d1._lease_available_chunks()
        leased_2 = d2._lease_available_chunks()

        assert len(leased_1) == 2
        assert len(leased_2) == 0

        by_job = {item.job_id: item for item in leased_1}
        assert by_job[ded_job_id].worker_id == w1_id
        assert by_job[dist_job_id].worker_id == w2_id
        assert len({item.chunk_id for item in leased_1}) == 2
        assert len({item.worker_id for item in leased_1}) == 2
    finally:
        engine.dispose()


def test_worker_monitor_preserves_busy_status_while_chunk_is_leased(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    worker_client = WorkerClient(transport=httpx.ASGITransport(app=worker_app))

    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    monitor = WorkerMonitor(session_factory=session_factory, client=worker_client)

    try:
        with session_factory() as session:
            worker = Worker(
                name="Node 1",
                base_url="http://mock-node.local:8880",
                status="busy",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            session.add(worker)
            session.flush()

            job = Job(
                title="Monitor Race",
                slug="monitor-race",
                category="books",
                source_filename="race.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_1",
                execution_mode="distributed",
                status="processing",
                total_chapters=1,
                total_chunks=1,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(job_id=job.id, chapter_index=1, title="Ch 1", total_chunks=1)
            session.add(chapter)
            session.flush()

            chunk = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=0,
                text="In-flight chunk",
                status="leased",
                worker_id=worker.id,
                leased_at=datetime.now(UTC),
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=90),
            )
            session.add(chunk)
            session.commit()
            worker_id = worker.id
            chunk_id = chunk.id

        # Worker /health returns busy=False, but SQLite still has a leased chunk for this worker
        updated = asyncio.run(monitor.probe_and_update_worker(worker_id))
        assert updated is not None
        assert updated.status == "busy"

        # Once the chunk lease is released/completed, monitor transitions worker back to online
        with session_factory() as session:
            c = session.get(Chunk, chunk_id)
            assert c is not None
            c.status = "completed"
            session.commit()

        updated_after = asyncio.run(monitor.probe_and_update_worker(worker_id))
        assert updated_after is not None
        assert updated_after.status == "online"
    finally:
        engine.dispose()


def test_concurrent_chapter_assembly_guarded_by_per_chapter_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    worker_client = WorkerClient(transport=httpx.ASGITransport(app=worker_app))

    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    assembly_calls = 0
    real_assemble = assembler_mod.assemble_chapter

    async def counting_assemble_chapter(**kwargs) -> float:
        nonlocal assembly_calls
        assembly_calls += 1
        await asyncio.sleep(0.05)
        return await real_assemble(**kwargs)

    monkeypatch.setattr(dispatcher_mod, "assemble_chapter", counting_assemble_chapter)

    try:
        with session_factory() as session:
            job = Job(
                title="Assembly Lock Test",
                slug="assembly-lock-test",
                category="books",
                source_filename="lock.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_1",
                execution_mode="distributed",
                status="assembling",
                total_chapters=1,
                total_chunks=2,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(
                job_id=job.id,
                chapter_index=1,
                title="Ch 1",
                status="processing",
                total_chunks=2,
                completed_chunks=2,
            )
            session.add(chapter)
            session.flush()

            ch_dir = tmp_path / "work" / job.id / "ch_001"
            ch_dir.mkdir(parents=True, exist_ok=True)
            wav_paths: list[Path] = []
            for idx in range(2):
                synth = asyncio.run(
                    worker_client.synthesize(
                        "http://mock-node.local:8880",
                        text=f"Chunk {idx} text.",
                        voice_id="af_heart",
                        voice_hash=MockEngine().list_voices()[0].voice_hash,
                    )
                )
                wav_file = ch_dir / f"chunk_{idx:04d}.wav"
                wav_file.write_bytes(synth.wav_bytes)
                wav_paths.append(wav_file)
                session.add(
                    Chunk(
                        job_id=job.id,
                        chapter_id=chapter.id,
                        chunk_index=idx,
                        text=f"Chunk {idx} text.",
                        status="completed",
                        wav_path=str(wav_file.relative_to(tmp_path)),
                    )
                )
            session.commit()
            assembly = PendingAssembly(
                job_id=job.id,
                job_slug=job.slug,
                job_category=job.category,
                chapter_id=chapter.id,
                chapter_index=1,
                ordered_wavs=wav_paths,
                work_ch_dir=ch_dir,
            )
            job_id = job.id
            chapter_id = chapter.id

        dispatcher = HybridDispatcher(
            session_factory=session_factory,
            worker_client=worker_client,
            data_dir=tmp_path,
        )

        async def _race_two_assemblies() -> None:
            await asyncio.gather(
                dispatcher._run_assembly(assembly),
                dispatcher._run_assembly(assembly),
            )

        asyncio.run(_race_two_assemblies())

        assert assembly_calls == 1
        with session_factory() as session:
            refreshed_ch = session.get(Chapter, chapter_id)
            refreshed_job = session.get(Job, job_id)
            assert refreshed_ch is not None and refreshed_ch.status == "assembled"
            assert refreshed_job is not None and refreshed_job.status == "completed"
    finally:
        engine.dispose()


def test_cancel_while_chunk_in_flight_ignores_late_completion_and_frees_worker(
    tmp_path: Path,
) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    entered_synth = threading.Event()
    release_synth = threading.Event()
    finished_synth = threading.Event()

    async def on_synthesize(host: str, payload: dict[str, object], request: httpx.Request):
        entered_synth.set()
        while not release_synth.is_set():
            await asyncio.sleep(0.01)
        return None

    transport = RoutingMockTransport(
        {"worker-1.local": httpx.ASGITransport(app=worker_app)},
        on_synthesize=on_synthesize,
    )
    worker_client = WorkerClient(transport=transport)

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.02,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/workers",
                json={"name": "Node 1", "base_url": "http://worker-1.local:8880"},
            )
            assert reg.status_code == 201
            worker_id = reg.json()["id"]
            voice = client.get("/api/v1/voices").json()[0]

            create_res = client.post(
                "/api/v1/jobs",
                files={
                    "file": (
                        "inflight.txt",
                        b"Single chunk cancelled mid-flight.",
                        "text/plain",
                    )
                },
                data={
                    "title": "Inflight Cancel",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "distributed",
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

            # Wait until worker is actively inside POST /v1/synthesize
            assert entered_synth.wait(timeout=5.0)

            # Cancel the job while synthesis is in flight
            cancel_res = client.post(f"/api/v1/jobs/{job_id}/cancel")
            assert cancel_res.status_code == 200
            assert cancel_res.json()["status"] == "cancelled"

            # Now let the worker return its 200 OK WAV response
            release_synth.set()

            # Wait until worker transitions back to online after finishing the in-flight call
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                workers = client.get("/api/v1/workers").json()
                node = next(w for w in workers if w["id"] == worker_id)
                if node["status"] == "online":
                    finished_synth.set()
                    break
                time.sleep(0.02)

            assert finished_synth.is_set(), "Worker did not return to online after in-flight cancel"

            # Verify job remained cancelled, did not complete/assemble, and created no FLAC
            detail = client.get(f"/api/v1/jobs/{job_id}").json()
            assert detail["status"] == "cancelled"
            assert detail["completed_chunks"] == 0
            assert detail["completed_chapters"] == 0
            lib_dir = tmp_path / "library" / "books" / f"inflight-cancel_{job_id[:8]}"
            assert not lib_dir.exists()
    finally:
        release_synth.set()
        app.state.engine.dispose()


def test_distributed_job_failure_clears_sibling_lease_and_reaper_skips_failed_job(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    class DummyClient:
        async def synthesize(self, *args, **kwargs) -> SynthesisResponse:
            raise AssertionError("Should not synthesize in unit failure test")

    now = datetime.now(UTC)
    try:
        with session_factory() as session:
            worker_a = Worker(
                name="Worker A",
                base_url="http://worker-a.local:8880",
                status="busy",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            worker_b = Worker(
                name="Worker B",
                base_url="http://worker-b.local:8880",
                status="busy",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            session.add_all([worker_a, worker_b])
            session.flush()

            job = Job(
                title="Sibling Lease Failure",
                slug="sibling-lease-failure",
                category="books",
                source_filename="sibling.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_1",
                execution_mode="distributed",
                status="processing",
                total_chapters=1,
                total_chunks=2,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(
                job_id=job.id,
                chapter_index=1,
                title="Chapter 1",
                status="processing",
                total_chunks=2,
            )
            session.add(chapter)
            session.flush()

            chunk_a = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=0,
                text="Chunk A fails terminally.",
                status="leased",
                worker_id=worker_a.id,
                leased_at=now,
                lease_expires_at=now + timedelta(seconds=90),
                retry_count=2,
            )
            chunk_b = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=1,
                text="Chunk B holds a sibling lease.",
                status="leased",
                worker_id=worker_b.id,
                leased_at=now - timedelta(seconds=120),
                lease_expires_at=now - timedelta(seconds=10),
                retry_count=0,
            )
            session.add_all([chunk_a, chunk_b])
            session.commit()

            job_id = job.id
            chapter_id = chapter.id
            chunk_a_id = chunk_a.id
            chunk_b_id = chunk_b.id
            worker_a_id = worker_a.id
            worker_b_id = worker_b.id

        dispatcher = HybridDispatcher(
            session_factory=session_factory,
            worker_client=DummyClient(),  # type: ignore[arg-type]
            data_dir=tmp_path,
            max_retries=3,
        )

        # Worker A fails Chunk A on attempt 3 -> job transitions to failed
        dispatcher._handle_chunk_failure(
            job_id=job_id,
            chapter_id=chapter_id,
            chunk_id=chunk_a_id,
            worker_id=worker_a_id,
            error=WorkerSynthesisError("HTTP 500", status_code=500, retryable=True),
        )

        with session_factory() as session:
            j = session.get(Job, job_id)
            ca = session.get(Chunk, chunk_a_id)
            cb = session.get(Chunk, chunk_b_id)
            wb = session.get(Worker, worker_b_id)
            assert j is not None and ca is not None and cb is not None and wb is not None

            assert j.status == "failed"
            assert j.error_message is not None
            original_error = j.error_message

            assert ca.status == "failed"
            assert cb.status == "pending"
            assert cb.worker_id is None
            assert cb.leased_at is None
            assert cb.lease_expires_at is None
            assert cb.retry_count == 0
            assert wb.status == "online"

        # Running reap_expired_leases now is a no-op and preserves Worker B online & job error
        assert dispatcher.reap_expired_leases() == 0

        # Even if an orphaned expired lease existed on a failed job, reaper must not mark
        # Worker B offline, increment retry_count, or overwrite job.error_message.
        with session_factory() as session:
            cb = session.get(Chunk, chunk_b_id)
            wb = session.get(Worker, worker_b_id)
            assert cb is not None and wb is not None
            cb.status = "leased"
            cb.worker_id = worker_b_id
            cb.leased_at = now - timedelta(seconds=120)
            cb.lease_expires_at = now - timedelta(seconds=10)
            wb.status = "busy"
            session.commit()

        assert dispatcher.reap_expired_leases() == 0

        with session_factory() as session:
            j = session.get(Job, job_id)
            cb = session.get(Chunk, chunk_b_id)
            wb = session.get(Worker, worker_b_id)
            assert j is not None and cb is not None and wb is not None
            assert j.status == "failed"
            assert j.error_message == original_error
            assert cb.status == "pending"
            assert cb.worker_id is None
            assert cb.retry_count == 0
            assert wb.status == "online"
    finally:
        engine.dispose()


def test_chunk_failure_guards_offline_and_503_worker_status(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    class DummyClient:
        async def synthesize(self, *args, **kwargs) -> SynthesisResponse:
            raise AssertionError("Should not synthesize in unit failure guard test")

    now = datetime.now(UTC)
    try:
        with session_factory() as session:
            offline_worker = Worker(
                name="Offline Worker",
                base_url="http://offline.local:8880",
                status="offline",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            busy_worker = Worker(
                name="Busy Worker",
                base_url="http://busy.local:8880",
                status="busy",
                engine="mock",
                device_type="cpu",
                voices_json="[]",
            )
            session.add_all([offline_worker, busy_worker])
            session.flush()

            job = Job(
                title="Status Guard Test",
                slug="status-guard-test",
                category="books",
                source_filename="guard.txt",
                source_format="txt",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash="hash_1",
                execution_mode="distributed",
                status="processing",
                total_chapters=1,
                total_chunks=2,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(
                job_id=job.id,
                chapter_index=1,
                title="Chapter 1",
                status="processing",
                total_chunks=2,
            )
            session.add(chapter)
            session.flush()

            # Chunk 0 was already reaped (pending, worker_id=None) before offline_worker returns 500
            chunk_reaped = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=0,
                text="Already reaped chunk.",
                status="pending",
                worker_id=None,
                retry_count=1,
            )
            # Chunk 1 is leased to busy_worker which returns 503 Service Unavailable
            chunk_503 = Chunk(
                job_id=job.id,
                chapter_id=chapter.id,
                chunk_index=1,
                text="Busy worker chunk.",
                status="leased",
                worker_id=busy_worker.id,
                leased_at=now,
                lease_expires_at=now + timedelta(seconds=90),
                retry_count=0,
            )
            session.add_all([chunk_reaped, chunk_503])
            session.commit()

            job_id = job.id
            chapter_id = chapter.id
            chunk_reaped_id = chunk_reaped.id
            chunk_503_id = chunk_503.id
            offline_worker_id = offline_worker.id
            busy_worker_id = busy_worker.id

        dispatcher = HybridDispatcher(
            session_factory=session_factory,
            worker_client=DummyClient(),  # type: ignore[arg-type]
            data_dir=tmp_path,
            max_retries=3,
        )

        # 1. Late non-transport error after lease reap must not flip offline_worker to online
        dispatcher._handle_chunk_failure(
            job_id=job_id,
            chapter_id=chapter_id,
            chunk_id=chunk_reaped_id,
            worker_id=offline_worker_id,
            error=WorkerSynthesisError("Late HTTP 500", status_code=500, retryable=True),
        )
        with session_factory() as session:
            ow = session.get(Worker, offline_worker_id)
            cr = session.get(Chunk, chunk_reaped_id)
            assert ow is not None and cr is not None
            assert ow.status == "offline"
            assert cr.retry_count == 1

        # 2. Even if offline_worker owns the lease, a non-transport error must not flip it online
        with session_factory() as session:
            cr = session.get(Chunk, chunk_reaped_id)
            assert cr is not None
            cr.status = "leased"
            cr.worker_id = offline_worker_id
            cr.leased_at = now
            cr.lease_expires_at = now + timedelta(seconds=90)
            session.commit()

        dispatcher._handle_chunk_failure(
            job_id=job_id,
            chapter_id=chapter_id,
            chunk_id=chunk_reaped_id,
            worker_id=offline_worker_id,
            error=WorkerSynthesisError("HTTP 500", status_code=500, retryable=True),
        )
        with session_factory() as session:
            ow = session.get(Worker, offline_worker_id)
            cr = session.get(Chunk, chunk_reaped_id)
            assert ow is not None and cr is not None
            assert ow.status == "offline"
            assert cr.status == "pending"
            assert cr.retry_count == 2

        # 3. 503 Service Unavailable must release chunk to pending while keeping busy_worker busy
        dispatcher._handle_chunk_failure(
            job_id=job_id,
            chapter_id=chapter_id,
            chunk_id=chunk_503_id,
            worker_id=busy_worker_id,
            error=WorkerSynthesisError("Worker busy", status_code=503, retryable=True),
        )
        with session_factory() as session:
            bw = session.get(Worker, busy_worker_id)
            c503 = session.get(Chunk, chunk_503_id)
            assert bw is not None and c503 is not None
            assert bw.status == "busy"
            assert c503.status == "pending"
            assert c503.worker_id is None
            assert c503.retry_count == 1
    finally:
        engine.dispose()
