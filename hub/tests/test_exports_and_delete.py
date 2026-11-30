from __future__ import annotations

import asyncio
import io
import json
import math
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.db.engine import Base, create_db_engine, create_session_factory
from homeros_hub.db.models import Chapter, Chunk, Export, Job, Worker
from homeros_hub.export.transcoder import (
    Transcoder,
    UnsupportedExportFormatError,
    _transcode_chapters_sync,
)
from homeros_hub.main import create_app
from homeros_hub.orchestration.assembler import assemble_chapter
from homeros_hub.workers.client import SynthesisResponse, WorkerClient
from homeros_worker.engines.mock import MockEngine
from homeros_worker.main import create_app as create_worker_app


def _make_sine_wav(duration_seconds: float = 0.3, freq_hz: float = 440.0) -> bytes:
    sample_rate = 24000
    n_frames = int(sample_rate * duration_seconds)
    samples = [
        int(10000 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)) for i in range(n_frames)
    ]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _seed_completed_two_chapter_job(
    tmp_path: Path,
) -> tuple[Transcoder, str, object, object]:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as session:
        job = Job(
            title="The Odyssey",
            slug="the-odyssey",
            category="books",
            source_filename="odyssey.md",
            source_format="md",
            engine="mock",
            voice_id="af_heart",
            voice_name="English US - Heart (Female)",
            voice_hash="hash-123",
            speed=1.0,
            execution_mode="dedicated",
            status="completed",
            total_chapters=2,
            completed_chapters=2,
            total_chunks=2,
            completed_chunks=2,
        )
        session.add(job)
        session.flush()
        job_id = job.id

        ch_dir = tmp_path / "library" / "books" / f"the-odyssey_{job_id[:8]}" / "chapters"
        ch_dir.mkdir(parents=True, exist_ok=True)
        work_dir = tmp_path / "work" / job_id
        work_dir.mkdir(parents=True, exist_ok=True)

        wav1 = work_dir / "ch1.wav"
        wav2 = work_dir / "ch2.wav"
        wav1.write_bytes(_make_sine_wav(0.35, 440.0))
        wav2.write_bytes(_make_sine_wav(0.45, 660.0))

        flac1 = ch_dir / "chapter_001.flac"
        flac2 = ch_dir / "chapter_002.flac"
        dur1 = asyncio.run(assemble_chapter(chunk_wav_paths=[wav1], output_flac_path=flac1))
        dur2 = asyncio.run(assemble_chapter(chunk_wav_paths=[wav2], output_flac_path=flac2))

        session.add_all(
            [
                Chapter(
                    job_id=job_id,
                    chapter_index=1,
                    title="Book I: Telemachus",
                    status="assembled",
                    master_path=flac1.relative_to(tmp_path).as_posix(),
                    duration_seconds=dur1,
                    total_chunks=1,
                    completed_chunks=1,
                ),
                Chapter(
                    job_id=job_id,
                    chapter_index=2,
                    title="Book II: The Assembly",
                    status="assembled",
                    master_path=flac2.relative_to(tmp_path).as_posix(),
                    duration_seconds=dur2,
                    total_chunks=1,
                    completed_chunks=1,
                ),
            ]
        )
        job.duration_seconds = round(dur1 + dur2, 3)
        session.commit()

    transcoder = Transcoder(session_factory=session_factory, data_dir=tmp_path)
    return transcoder, job_id, session_factory, engine


def test_transcoder_exports_mp3_m4b_with_chapters_wav_and_caches(tmp_path: Path) -> None:
    transcoder, job_id, session_factory, engine = _seed_completed_two_chapter_job(tmp_path)
    try:
        # 1. MP3 export
        mp3_artifact = asyncio.run(
            transcoder.get_or_create_export(job_id=job_id, export_format="mp3")
        )
        assert mp3_artifact.file_path.exists()
        assert mp3_artifact.file_size_bytes > 0
        assert mp3_artifact.filename == "the-odyssey.mp3"
        assert mp3_artifact.media_type == "audio/mpeg"
        assert mp3_artifact.cached is False

        # Second MP3 request must be served from cache without calling ffmpeg
        with patch("homeros_hub.export.transcoder._run_subprocess") as run_mock:
            cached_mp3 = asyncio.run(
                transcoder.get_or_create_export(job_id=job_id, export_format="mp3")
            )
            assert run_mock.call_count == 0
            assert cached_mp3.cached is True
            assert cached_mp3.file_path == mp3_artifact.file_path

        # If cached file is deleted on disk, rebuild cleanly
        mp3_artifact.file_path.unlink()
        rebuilt_mp3 = asyncio.run(
            transcoder.get_or_create_export(job_id=job_id, export_format="mp3")
        )
        assert rebuilt_mp3.file_path.exists()
        assert rebuilt_mp3.cached is False

        # 2. M4B export with 2 chapters verified via ffprobe
        m4b_artifact = asyncio.run(
            transcoder.get_or_create_export(job_id=job_id, export_format="m4b")
        )
        assert m4b_artifact.file_path.exists()
        assert m4b_artifact.filename == "the-odyssey.m4b"
        assert m4b_artifact.media_type == "audio/mp4"

        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_chapters",
                "-of",
                "json",
                str(m4b_artifact.file_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        chapters = json.loads(probe.stdout)["chapters"]
        assert len(chapters) == 2
        assert chapters[0]["tags"]["title"] == "Book I: Telemachus"
        assert chapters[1]["tags"]["title"] == "Book II: The Assembly"

        # 3. WAV export (24kHz mono PCM_16)
        wav_artifact = asyncio.run(
            transcoder.get_or_create_export(job_id=job_id, export_format="wav")
        )
        assert wav_artifact.file_path.exists()
        assert wav_artifact.filename == "the-odyssey.wav"
        assert wav_artifact.media_type == "audio/wav"
        with wave.open(str(wav_artifact.file_path), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 24000
            assert wf.getnframes() > 0

        # 4. Unsupported format
        with pytest.raises(UnsupportedExportFormatError):
            asyncio.run(transcoder.get_or_create_export(job_id=job_id, export_format="ogg"))

        # Verify 3 rows recorded in exports table
        with session_factory() as session:
            rows = session.query(Export).filter(Export.job_id == job_id).all()
            assert {row.format for row in rows} == {"mp3", "m4b", "wav"}
    finally:
        engine.dispose()


def test_transcoder_deduplicates_concurrent_requests_for_same_job_and_format(
    tmp_path: Path,
) -> None:
    transcoder, job_id, _, engine = _seed_completed_two_chapter_job(tmp_path)
    calls = 0

    def slow_transcode(*args: object, **kwargs: object) -> Path:
        nonlocal calls
        calls += 1
        time.sleep(0.1)
        return _transcode_chapters_sync(*args, **kwargs)  # type: ignore[arg-type]

    async def run_concurrent() -> tuple[object, object]:
        return await asyncio.gather(
            transcoder.get_or_create_export(job_id=job_id, export_format="mp3"),
            transcoder.get_or_create_export(job_id=job_id, export_format="mp3"),
        )

    try:
        with patch(
            "homeros_hub.export.transcoder._transcode_chapters_sync", side_effect=slow_transcode
        ):
            first, second = asyncio.run(run_concurrent())

        assert calls == 1
        cached_flags = sorted([first.cached, second.cached])  # type: ignore[attr-defined]
        assert cached_flags == [False, True]
    finally:
        engine.dispose()


def test_api_multi_format_export_cache_and_delete_job(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    worker_client = WorkerClient(transport=httpx.ASGITransport(app=worker_app))

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    markdown_content = (
        b"# Prologue: Ithaca\n\n"
        b"The harbor lay calm beneath the morning sky as the council gathered.\n\n"
        b"## Voyage: Open Sea\n\n"
        b"With oars dipping in rhythm, the vessel crossed the wine-dark waters.\n"
    )

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/workers",
                json={"name": "Local Mock", "base_url": "http://mock-worker.local:8880"},
            )
            assert reg.status_code == 201
            voice = client.get("/api/v1/voices").json()[0]

            create_res = client.post(
                "/api/v1/jobs",
                files={"file": ("ithaca.md", markdown_content, "text/markdown")},
                data={
                    "title": "Ithaca Chronicles",
                    "category": "books",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "dedicated",
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

            deadline = time.monotonic() + 15.0
            detail = create_res.json()
            while time.monotonic() < deadline:
                detail = client.get(f"/api/v1/jobs/{job_id}").json()
                if detail["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.05)

            assert detail["status"] == "completed", f"Unexpected job state: {detail}"

            # Export MP3
            mp3_res = client.get(f"/api/v1/jobs/{job_id}/export?format=mp3")
            assert mp3_res.status_code == 200
            assert mp3_res.headers["content-type"].startswith("audio/mpeg")
            assert "attachment" in mp3_res.headers.get("content-disposition", "").lower()
            assert "ithaca-chronicles.mp3" in mp3_res.headers.get("content-disposition", "")
            assert len(mp3_res.content) > 0

            # Second MP3 download must hit cache without invoking ffmpeg
            with patch("homeros_hub.export.transcoder._run_subprocess") as run_mock:
                mp3_cached = client.get(f"/api/v1/jobs/{job_id}/export?format=mp3")
                assert mp3_cached.status_code == 200
                assert run_mock.call_count == 0
                assert mp3_cached.content == mp3_res.content

            # Export M4B and verify 2 chapter markers with expected titles via ffprobe
            m4b_res = client.get(f"/api/v1/jobs/{job_id}/export?format=m4b")
            assert m4b_res.status_code == 200
            assert m4b_res.headers["content-type"].startswith("audio/mp4")
            assert "ithaca-chronicles.m4b" in m4b_res.headers.get("content-disposition", "")

            m4b_probe_file = tmp_path / "downloaded.m4b"
            m4b_probe_file.write_bytes(m4b_res.content)
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_chapters",
                    "-of",
                    "json",
                    str(m4b_probe_file),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            chapters = json.loads(probe.stdout)["chapters"]
            assert len(chapters) == 2
            assert chapters[0]["tags"]["title"] == "Prologue: Ithaca"
            assert chapters[1]["tags"]["title"] == "Voyage: Open Sea"

            # Export WAV
            wav_res = client.get(f"/api/v1/jobs/{job_id}/export?format=wav")
            assert wav_res.status_code == 200
            assert wav_res.headers["content-type"].startswith("audio/wav")
            with wave.open(io.BytesIO(wav_res.content), "rb") as wf:
                assert wf.getnchannels() == 1
                assert wf.getsampwidth() == 2
                assert wf.getframerate() == 24000

            # Unsupported format returns 422
            bad_fmt = client.get(f"/api/v1/jobs/{job_id}/export?format=flac")
            assert bad_fmt.status_code == 422

            # Seed an ephemeral work file to ensure DELETE also removes data/work/<job_id>
            work_dir = tmp_path / "work" / job_id
            work_dir.mkdir(parents=True, exist_ok=True)
            (work_dir / "leftover.tmp").write_bytes(b"ephemeral")

            uploads_dir = tmp_path / "uploads" / job_id
            library_dir = tmp_path / "library" / "books" / f"ithaca-chronicles_{job_id[:8]}"
            assert uploads_dir.exists()
            assert work_dir.exists()
            assert library_dir.exists()

            # DELETE /api/v1/jobs/{job_id} removes DB rows and all disk artifacts
            del_res = client.delete(f"/api/v1/jobs/{job_id}")
            assert del_res.status_code == 204
            assert not uploads_dir.exists()
            assert not work_dir.exists()
            assert not library_dir.exists()

            assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
            assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 404

            with app.state.session_factory() as session:
                assert session.query(Job).filter(Job.id == job_id).count() == 0
                assert session.query(Chapter).filter(Chapter.job_id == job_id).count() == 0
                assert session.query(Chunk).filter(Chunk.job_id == job_id).count() == 0
                assert session.query(Export).filter(Export.job_id == job_id).count() == 0
    finally:
        app.state.engine.dispose()


def test_export_returns_409_when_job_not_completed_and_delete_releases_active_worker(
    tmp_path: Path,
) -> None:
    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app = create_app(settings=settings)

    try:
        with TestClient(app) as client:
            with app.state.session_factory() as session:
                worker = Worker(
                    name="Busy Node",
                    base_url="http://10.0.0.9:8880",
                    status="busy",
                    engine="mock",
                    device_type="cpu",
                    voices_json="[]",
                )
                session.add(worker)
                session.flush()

                job = Job(
                    title="In Progress",
                    slug="in-progress",
                    category="articles",
                    source_filename="draft.txt",
                    source_format="txt",
                    engine="mock",
                    voice_id="af_heart",
                    voice_name="Heart",
                    voice_hash="hash-1",
                    status="processing",
                    total_chapters=1,
                    total_chunks=1,
                )
                session.add(job)
                session.flush()

                chapter = Chapter(
                    job_id=job.id,
                    chapter_index=1,
                    title="Draft",
                    status="processing",
                    total_chunks=1,
                )
                session.add(chapter)
                session.flush()

                session.add(
                    Chunk(
                        job_id=job.id,
                        chapter_id=chapter.id,
                        chunk_index=0,
                        text="Still synthesizing.",
                        status="leased",
                        worker_id=worker.id,
                    )
                )
                session.commit()
                job_id = job.id
                worker_id = worker.id

            export_res = client.get(f"/api/v1/jobs/{job_id}/export?format=mp3")
            assert export_res.status_code == 409

            del_res = client.delete(f"/api/v1/jobs/{job_id}")
            assert del_res.status_code == 204

            with app.state.session_factory() as session:
                refreshed_worker = session.get(Worker, worker_id)
                assert refreshed_worker is not None
                assert refreshed_worker.status == "online"
    finally:
        app.state.engine.dispose()


def test_delete_cancels_live_in_flight_synthesis_task_restores_worker_and_cleans_disk(
    tmp_path: Path,
) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    worker_transport = httpx.ASGITransport(app=worker_app)

    synth_started = threading.Event()
    synth_cancelled = threading.Event()

    class BlockingWorkerClient(WorkerClient):
        async def synthesize(
            self,
            base_url: str,
            *,
            text: str,
            voice_id: str,
            voice_hash: str,
            lang: str = "en-us",
            speed: float = 1.0,
        ) -> SynthesisResponse:
            synth_started.set()
            block_forever = asyncio.Event()
            try:
                await block_forever.wait()
            except asyncio.CancelledError:
                synth_cancelled.set()
                raise
            raise AssertionError("Unreachable")

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.05,
    )
    app = create_app(
        settings=settings,
        worker_client=BlockingWorkerClient(transport=worker_transport),
    )

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/workers",
                json={"name": "Blocking Node", "base_url": "http://blocking-worker.local:8880"},
            )
            assert reg.status_code == 201
            worker_id = reg.json()["id"]
            voice = client.get("/api/v1/voices").json()[0]

            create_res = client.post(
                "/api/v1/jobs",
                files={
                    "file": (
                        "live.md",
                        b"# Chapter One\n\n"
                        b"This sentence stays in flight while we delete the job.\n",
                        "text/markdown",
                    )
                },
                data={
                    "title": "Live Cancel",
                    "category": "books",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "execution_mode": "dedicated",
                    "target_worker_id": worker_id,
                },
            )
            assert create_res.status_code == 201
            job_id = create_res.json()["id"]

            assert synth_started.wait(timeout=5.0), "Expected dispatcher to start chunk synthesis."

            # Confirm the worker is currently busy with the live in-flight task
            workers_before = client.get("/api/v1/workers").json()
            assert next(w for w in workers_before if w["id"] == worker_id)["status"] == "busy"

            uploads_dir = tmp_path / "uploads" / job_id
            work_dir = tmp_path / "work" / job_id
            library_dir = tmp_path / "library" / "books" / f"live-cancel_{job_id[:8]}"
            work_dir.mkdir(parents=True, exist_ok=True)
            (work_dir / "partial.wav").write_bytes(b"partial")
            assert uploads_dir.exists()

            del_res = client.delete(f"/api/v1/jobs/{job_id}")
            assert del_res.status_code == 204
            assert synth_cancelled.is_set(), "In-flight synthesis task was not cancelled."

            workers_after = client.get("/api/v1/workers").json()
            assert next(w for w in workers_after if w["id"] == worker_id)["status"] == "online"

            assert not uploads_dir.exists()
            assert not work_dir.exists()
            assert not library_dir.exists()
            assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
    finally:
        app.state.engine.dispose()
