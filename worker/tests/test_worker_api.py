from __future__ import annotations

import io
import struct
import threading
import wave

from fastapi.testclient import TestClient

from homeros_worker.engines.base import EngineAdapter, SynthesisResult, VoiceInfo
from homeros_worker.engines.mock import MockEngine
from homeros_worker.main import create_app


def _parse_wav(data: bytes) -> tuple[int, int, int, int, bytes]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        return (
            wf.getnchannels(),
            wf.getsampwidth(),
            wf.getframerate(),
            wf.getnframes(),
            wf.readframes(wf.getnframes()),
        )


def test_mock_engine_implements_engine_adapter_protocol() -> None:
    engine = MockEngine()
    assert isinstance(engine, EngineAdapter)


def test_health_returns_capabilities_and_voice_inventory() -> None:
    app = create_app(engine=MockEngine())
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["busy"] is False
    assert payload["engine"] == "mock"
    assert isinstance(payload["engine_version"], str) and payload["engine_version"]
    assert payload["device_type"] == "cpu"
    assert payload["sample_rate"] == 24000

    voices = payload["voices"]
    assert isinstance(voices, list) and len(voices) >= 1
    first_voice = voices[0]
    assert set(first_voice.keys()) == {"id", "name", "lang", "voice_hash", "is_custom"}
    assert len(first_voice["voice_hash"]) == 64
    assert first_voice["is_custom"] is False


def test_synthesize_returns_valid_24khz_mono_pcm16_wav_with_trailing_silence() -> None:
    app = create_app(engine=MockEngine())
    client = TestClient(app)

    voice = client.get("/health").json()["voices"][0]
    request_body = {
        "text": "Call me Ishmael. Some years ago, never mind how long precisely.",
        "voice_id": voice["id"],
        "voice_hash": voice["voice_hash"],
        "lang": voice["lang"],
        "speed": 1.0,
    }

    response = client.post("/v1/synthesize", json=request_body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/wav")
    assert response.headers["x-sample-rate"] == "24000"

    duration_header = float(response.headers["x-duration-seconds"])
    assert duration_header > 0.15

    channels, sampwidth, framerate, nframes, raw_frames = _parse_wav(response.content)
    assert channels == 1
    assert sampwidth == 2
    assert framerate == 24000
    assert abs((nframes / framerate) - duration_header) < 0.02

    # Trailing 150ms (3600 samples at 24kHz) must be silence.
    trailing_samples = 3600
    assert nframes > trailing_samples
    samples = struct.unpack(f"<{nframes}h", raw_frames)
    assert all(s == 0 for s in samples[-trailing_samples:])
    # Leading audio must contain non-silent sine-wave signal.
    assert any(s != 0 for s in samples[:-trailing_samples])

    # Deterministic output for identical input.
    second_response = client.post("/v1/synthesize", json=request_body)
    assert second_response.status_code == 200
    assert second_response.content == response.content


def test_synthesize_returns_409_on_voice_hash_mismatch() -> None:
    app = create_app(engine=MockEngine())
    client = TestClient(app)

    voice = client.get("/health").json()["voices"][0]
    response = client.post(
        "/v1/synthesize",
        json={
            "text": "Hello world.",
            "voice_id": voice["id"],
            "voice_hash": "0" * 64,
            "lang": voice["lang"],
            "speed": 1.0,
        },
    )
    assert response.status_code == 409


def test_synthesize_returns_422_on_empty_or_whitespace_text() -> None:
    app = create_app(engine=MockEngine())
    client = TestClient(app)

    voice = client.get("/health").json()["voices"][0]
    for bad_text in ("", "   \n\t  "):
        response = client.post(
            "/v1/synthesize",
            json={
                "text": bad_text,
                "voice_id": voice["id"],
                "voice_hash": voice["voice_hash"],
                "lang": voice["lang"],
                "speed": 1.0,
            },
        )
        assert response.status_code == 422


def test_synthesize_returns_422_on_unknown_voice_id() -> None:
    app = create_app(engine=MockEngine())
    client = TestClient(app)

    response = client.post(
        "/v1/synthesize",
        json={
            "text": "Hello world.",
            "voice_id": "nonexistent_voice",
            "voice_hash": "a" * 64,
            "lang": "en-us",
            "speed": 1.0,
        },
    )
    assert response.status_code == 422


def test_synthesize_returns_503_when_worker_is_busy() -> None:
    started = threading.Event()
    release = threading.Event()
    inner = MockEngine()

    class BlockingEngine:
        engine_name = inner.engine_name
        engine_version = inner.engine_version
        device_type = inner.device_type
        sample_rate = inner.sample_rate

        def list_voices(self) -> list[VoiceInfo]:
            return inner.list_voices()

        def synthesize(
            self,
            text: str,
            voice_id: str,
            lang: str = "en-us",
            speed: float = 1.0,
        ) -> SynthesisResult:
            started.set()
            release.wait(timeout=5.0)
            return inner.synthesize(text=text, voice_id=voice_id, lang=lang, speed=speed)

    app = create_app(engine=BlockingEngine())
    client = TestClient(app)
    voice = client.get("/health").json()["voices"][0]
    payload = {
        "text": "Concurrent request guard test.",
        "voice_id": voice["id"],
        "voice_hash": voice["voice_hash"],
        "lang": voice["lang"],
        "speed": 1.0,
    }

    first_status: list[int] = []

    def run_first() -> None:
        resp = client.post("/v1/synthesize", json=payload)
        first_status.append(resp.status_code)

    worker_thread = threading.Thread(target=run_first)
    worker_thread.start()
    assert started.wait(timeout=5.0)

    try:
        health_while_busy = client.get("/health")
        assert health_while_busy.status_code == 200
        assert health_while_busy.json()["busy"] is True

        second_resp = client.post("/v1/synthesize", json=payload)
        assert second_resp.status_code == 503
    finally:
        release.set()
        worker_thread.join(timeout=5.0)

    assert first_status == [200]
