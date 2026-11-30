from __future__ import annotations

import io
import time
import wave
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.main import create_app
from homeros_hub.workers.client import WorkerClient
from homeros_worker.engines.mock import MockEngine
from homeros_worker.main import create_app as create_worker_app


def test_end_to_end_markdown_to_flac_and_wav_download(tmp_path: Path) -> None:
    worker_app = create_worker_app(engine=MockEngine())
    worker_transport = httpx.ASGITransport(app=worker_app)
    worker_client = WorkerClient(transport=worker_transport)

    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=False,
        dispatcher_enabled=True,
        dispatcher_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_client=worker_client)

    markdown_content = (
        b"# Chapter One: The Shore\n\n"
        b"Dawn rose with **rosy fingers** over the quiet cove. "
        b"The sailors loaded fresh provisions aboard the black-prowed ship "
        b"and checked every oar.\n\n"
        b"## Chapter Two: Open Waters\n\n"
        b"A steady west wind filled the linen sail as the island faded behind them. "
        b"Read [the ancient log](https://example.com/log) to remember the course across the sea.\n"
    )

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/workers",
                json={"name": "Mock Local Node", "base_url": "http://mock-worker.local:8880"},
            )
            assert reg.status_code == 201
            worker_data = reg.json()
            assert worker_data["status"] == "online"
            assert worker_data["engine"] == "mock"

            voices_res = client.get("/api/v1/voices")
            assert voices_res.status_code == 200
            voices = voices_res.json()
            assert len(voices) >= 1
            voice = voices[0]

            create_res = client.post(
                "/api/v1/jobs",
                files={"file": ("odyssey_excerpt.md", markdown_content, "text/markdown")},
                data={
                    "title": "Odyssey Excerpt",
                    "category": "books",
                    "engine": voice["engine"],
                    "voice_id": voice["voice_id"],
                    "voice_hash": voice["voice_hash"],
                    "speed": "1.0",
                    "execution_mode": "dedicated",
                    "target_worker_id": worker_data["id"],
                },
            )
            assert create_res.status_code == 201
            created_job = create_res.json()
            job_id = created_job["id"]
            assert created_job["title"] == "Odyssey Excerpt"
            assert created_job["source_format"] == "md"
            assert created_job["total_chapters"] == 2
            assert created_job["total_chunks"] >= 2
            assert created_job["voice_name"] == voice["name"]

            # Wait for background dispatcher to synthesize chunks and assemble FLACs
            deadline = time.monotonic() + 15.0
            detail = created_job
            while time.monotonic() < deadline:
                detail_res = client.get(f"/api/v1/jobs/{job_id}")
                assert detail_res.status_code == 200
                detail = detail_res.json()
                if detail["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.05)

            assert detail["status"] == "completed", f"Unexpected job state: {detail}"
            assert detail["completed_chapters"] == 2
            assert detail["completed_chunks"] == detail["total_chunks"]
            assert detail["progress_percent"] == 100.0
            assert detail["duration_seconds"] is not None and detail["duration_seconds"] > 0

            # Verify chapter_001.flac and chapter_002.flac exist and are non-empty
            library_chapters_dir = (
                tmp_path
                / "library"
                / "books"
                / f"odyssey-excerpt_{job_id[:8]}"
                / "chapters"
            )
            ch1_flac = library_chapters_dir / "chapter_001.flac"
            ch2_flac = library_chapters_dir / "chapter_002.flac"
            assert ch1_flac.exists() and ch1_flac.stat().st_size > 0
            assert ch2_flac.exists() and ch2_flac.stat().st_size > 0

            # Verify ephemeral chunk WAV directories were cleaned up
            assert not (tmp_path / "work" / job_id / "ch_001").exists()
            assert not (tmp_path / "work" / job_id / "ch_002").exists()

            # Verify job appears in list endpoint
            jobs_list = client.get("/api/v1/jobs?category=books&status=completed")
            assert jobs_list.status_code == 200
            assert any(item["id"] == job_id for item in jobs_list.json())

            # Download .wav and validate PCM_16 24kHz mono audio
            export_res = client.get(f"/api/v1/jobs/{job_id}/export?format=wav")
            assert export_res.status_code == 200
            assert export_res.headers["content-type"].startswith("audio/wav")
            assert "odyssey-excerpt.wav" in export_res.headers.get("content-disposition", "")

            with wave.open(io.BytesIO(export_res.content), "rb") as wf:
                assert wf.getnchannels() == 1
                assert wf.getsampwidth() == 2
                assert wf.getframerate() == 24000
                assert wf.getnframes() > 0

            # Non-WAV format is rejected in T-04
            mp3_res = client.get(f"/api/v1/jobs/{job_id}/export?format=mp3")
            assert mp3_res.status_code == 422
    finally:
        app.state.engine.dispose()


def test_create_job_validation_rejects_unsupported_format_empty_doc_and_invalid_mode(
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
            base_data = {
                "engine": "mock",
                "voice_id": "af_heart",
                "voice_hash": "hash_123",
                "execution_mode": "dedicated",
            }

            bad_ext = client.post(
                "/api/v1/jobs",
                files={
                    "file": (
                        "book.docx",
                        b"PK\x03\x04",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data=base_data,
            )
            assert bad_ext.status_code == 422

            empty_doc = client.post(
                "/api/v1/jobs",
                files={"file": ("empty.md", b"# Empty\n\n***\nIV\n", "text/markdown")},
                data=base_data,
            )
            assert empty_doc.status_code == 422

            invalid_mode = client.post(
                "/api/v1/jobs",
                files={"file": ("ok.txt", b"Hello world from Homeros.", "text/plain")},
                data={**base_data, "execution_mode": "invalid_mode"},
            )
            assert invalid_mode.status_code == 422

            distributed = client.post(
                "/api/v1/jobs",
                files={"file": ("ok.txt", b"Hello world from Homeros.", "text/plain")},
                data={**base_data, "execution_mode": "distributed"},
            )
            assert distributed.status_code == 201
            assert distributed.json()["execution_mode"] == "distributed"
            assert distributed.json()["target_worker_id"] is None

            traversal = client.post(
                "/api/v1/jobs",
                files={
                    "file": (
                        "../../nested/..\\..\\safe_story.md",
                        b"# Safe\n\nThis text stays strictly inside the job upload folder.",
                        "text/markdown",
                    )
                },
                data=base_data,
            )
            assert traversal.status_code == 201
            job = traversal.json()
            assert job["source_filename"] == "safe_story.md"
            expected_upload = tmp_path / "uploads" / job["id"] / "safe_story.md"
            assert expected_upload.exists()
            assert not (tmp_path / "safe_story.md").exists()
    finally:
        app.state.engine.dispose()
