from __future__ import annotations

import asyncio
import io
import json
import math
import struct
import wave
from pathlib import Path

from homeros_hub.db.engine import Base, create_db_engine, create_session_factory
from homeros_hub.db.models import Chapter, Chunk, Job, Worker
from homeros_hub.orchestration.assembler import assemble_chapter, export_chapters_to_wav
from homeros_hub.orchestration.dispatcher import DedicatedDispatcher
from homeros_hub.workers.client import SynthesisResponse


def _make_sine_wav(duration_seconds: float = 0.25, freq_hz: float = 440.0) -> bytes:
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


def test_assembler_concats_chunks_into_flac_cleans_up_and_exports_wav(tmp_path: Path) -> None:
    work_ch_dir = tmp_path / "work" / "job1" / "ch_001"
    work_ch_dir.mkdir(parents=True)
    wav_1 = work_ch_dir / "chunk_0000.wav"
    wav_2 = work_ch_dir / "chunk_0001.wav"
    wav_1.write_bytes(_make_sine_wav(0.25, 440.0))
    wav_2.write_bytes(_make_sine_wav(0.25, 660.0))

    flac_path = tmp_path / "library" / "books" / "demo_12345678" / "chapters" / "chapter_001.flac"
    duration = asyncio.run(
        assemble_chapter(
            chunk_wav_paths=[wav_1, wav_2],
            output_flac_path=flac_path,
            cleanup_dir=work_ch_dir,
        )
    )

    assert flac_path.exists()
    assert flac_path.stat().st_size > 0
    assert 0.4 <= duration <= 0.65
    assert not work_ch_dir.exists()

    export_wav = tmp_path / "library" / "books" / "demo_12345678" / "exports" / "demo.wav"
    asyncio.run(export_chapters_to_wav(chapter_flac_paths=[flac_path], output_wav_path=export_wav))

    assert export_wav.exists()
    with wave.open(str(export_wav), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 24000
        assert wf.getnframes() > 0


def test_dedicated_dispatcher_auto_binds_first_matching_worker_and_completes_job(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'hub.db'}")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    class FakeWorkerClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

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
            self.calls.append((base_url, text))
            return SynthesisResponse(
                wav_bytes=_make_sine_wav(0.2),
                sample_rate=24000,
                duration_seconds=0.2,
            )

    fake_client = FakeWorkerClient()
    voice_hash = "hash_matching_v1"

    try:
        with session_factory() as session:
            wrong_worker = Worker(
                name="Wrong Hash Worker",
                base_url="http://10.0.0.1:8880",
                status="online",
                engine="mock",
                device_type="cpu",
                voices_json=json.dumps(
                    [
                        {
                            "id": "af_heart",
                            "name": "Heart",
                            "lang": "en-us",
                            "voice_hash": "hash_different",
                            "is_custom": False,
                        }
                    ]
                ),
            )
            good_worker = Worker(
                name="Good Worker",
                base_url="http://10.0.0.2:8880",
                status="online",
                engine="mock",
                device_type="cpu",
                voices_json=json.dumps(
                    [
                        {
                            "id": "af_heart",
                            "name": "Heart",
                            "lang": "en-us",
                            "voice_hash": voice_hash,
                            "is_custom": False,
                        }
                    ]
                ),
            )
            session.add_all([wrong_worker, good_worker])
            session.flush()

            job = Job(
                title="Test Story",
                slug="test-story",
                category="books",
                source_filename="story.md",
                source_format="md",
                engine="mock",
                voice_id="af_heart",
                voice_name="Heart",
                voice_hash=voice_hash,
                speed=1.0,
                execution_mode="dedicated",
                target_worker_id=None,
                status="queued",
                total_chapters=1,
                total_chunks=2,
            )
            session.add(job)
            session.flush()

            chapter = Chapter(
                job_id=job.id,
                chapter_index=1,
                title="Opening",
                status="pending",
                total_chunks=2,
            )
            session.add(chapter)
            session.flush()

            session.add_all(
                [
                    Chunk(
                        job_id=job.id,
                        chapter_id=chapter.id,
                        chunk_index=0,
                        text="First sentence of the opening chapter.",
                    ),
                    Chunk(
                        job_id=job.id,
                        chapter_id=chapter.id,
                        chunk_index=1,
                        text="Second sentence of the opening chapter.",
                    ),
                ]
            )
            session.commit()
            job_id = job.id
            good_worker_id = good_worker.id

        dispatcher = DedicatedDispatcher(
            session_factory=session_factory,
            worker_client=fake_client,  # type: ignore[arg-type]
            data_dir=tmp_path,
        )

        # Two chunks -> two dispatch ticks complete the entire job
        assert asyncio.run(dispatcher.dispatch_once()) is True
        assert asyncio.run(dispatcher.dispatch_once()) is True
        assert asyncio.run(dispatcher.dispatch_once()) is False

        assert len(fake_client.calls) == 2
        assert all(url == "http://10.0.0.2:8880" for url, _ in fake_client.calls)

        with session_factory() as session:
            refreshed_job = session.get(Job, job_id)
            assert refreshed_job is not None
            assert refreshed_job.status == "completed"
            assert refreshed_job.target_worker_id == good_worker_id
            assert refreshed_job.completed_chapters == 1
            assert refreshed_job.completed_chunks == 2
            assert refreshed_job.duration_seconds is not None and refreshed_job.duration_seconds > 0
            assert refreshed_job.completed_at is not None

            refreshed_chapter = refreshed_job.chapters[0]
            assert refreshed_chapter.status == "assembled"
            assert refreshed_chapter.master_path is not None
            assert (tmp_path / refreshed_chapter.master_path).exists()
            assert not (tmp_path / "work" / job_id / "ch_001").exists()
    finally:
        engine.dispose()
