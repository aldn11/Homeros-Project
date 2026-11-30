from __future__ import annotations

import io
import os
import struct
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from homeros_worker.config import WorkerSettings
from homeros_worker.engines.base import EngineAdapter
from homeros_worker.engines.kokoro_onnx import (
    KokoroOnnxEngine,
    build_espeak_config,
    create_onnx_session,
    detect_device_type,
)
from homeros_worker.main import create_app
from homeros_worker.voices.discovery import VOICE_TENSOR_SHAPE


class FakeKokoroBackend:
    """Offline stand-in for kokoro_onnx.Kokoro used in fast unit tests."""

    def __init__(
        self,
        *,
        voices: dict[str, np.ndarray] | None = None,
        sample_rate: int = 24000,
        providers: list[str] | None = None,
        on_create: Any = None,
    ) -> None:
        self.voices: dict[str, np.ndarray] = voices or {
            "af_heart": np.ones(VOICE_TENSOR_SHAPE, dtype=np.float32) * 0.25,
        }
        self._sample_rate = sample_rate
        self.calls: list[dict[str, Any]] = []
        self._on_create = on_create
        self.sess = _FakeOnnxSession(providers or ["CPUExecutionProvider"])

    def get_voices(self) -> list[str]:
        return sorted(self.voices.keys())

    def create(
        self,
        text: str,
        voice: str | np.ndarray,
        speed: float = 1.0,
        lang: str = "en-us",
    ) -> tuple[np.ndarray, int]:
        self.calls.append({"text": text, "voice": voice, "speed": speed, "lang": lang})
        if self._on_create is not None:
            self._on_create()
        # Return 0.25s of deterministic 440Hz float32 audio.
        t = np.arange(self._sample_rate // 4, dtype=np.float32) / self._sample_rate
        audio = (0.3 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        return audio, self._sample_rate


class _FakeOnnxSession:
    def __init__(self, providers: list[str]) -> None:
        self._providers = providers

    def get_providers(self) -> list[str]:
        return list(self._providers)


def _parse_wav(data: bytes) -> tuple[int, int, int, int, bytes]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        return (
            wf.getnchannels(),
            wf.getsampwidth(),
            wf.getframerate(),
            wf.getnframes(),
            wf.readframes(wf.getnframes()),
        )


def test_detect_device_type_maps_onnx_providers() -> None:
    assert detect_device_type(["CUDAExecutionProvider", "CPUExecutionProvider"]) == "cuda"
    assert detect_device_type(["ROCMExecutionProvider", "CPUExecutionProvider"]) == "rocm"
    assert detect_device_type(["CoreMLExecutionProvider", "CPUExecutionProvider"]) == "coreml"
    assert detect_device_type(["CPUExecutionProvider"]) == "cpu"
    assert detect_device_type([]) == "unknown"


def test_create_onnx_session_applies_thread_limits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def fake_inference_session(
        model_path: str, sess_options: Any, providers: list[str]
    ) -> _FakeOnnxSession:
        captured["model_path"] = model_path
        captured["intra"] = sess_options.intra_op_num_threads
        captured["inter"] = sess_options.inter_op_num_threads
        captured["providers"] = providers
        return _FakeOnnxSession(providers)

    monkeypatch.setattr(
        "onnxruntime.InferenceSession",
        fake_inference_session,
    )
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)

    model_file = tmp_path / "kokoro-v1.0.onnx"
    create_onnx_session(model_file, omp_num_threads=2, onnxruntime_num_threads=3)

    assert captured["model_path"] == str(model_file)
    assert captured["intra"] == 3
    assert captured["inter"] == 3
    assert os.environ["OMP_NUM_THREADS"] == "2"


def test_build_espeak_config_is_optional_and_cross_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PHONEMIZER_ESPEAK_LIBRARY", raising=False)
    monkeypatch.delenv("ESPEAK_DATA_PATH", raising=False)
    assert build_espeak_config() is None

    cfg = build_espeak_config(
        espeak_library_path="/custom/lib/libespeak-ng.so",
        espeak_data_path="/custom/share/espeak-ng-data",
    )
    assert cfg is not None
    assert cfg.lib_path == "/custom/lib/libespeak-ng.so"
    assert cfg.data_path == "/custom/share/espeak-ng-data"

    monkeypatch.setenv("PHONEMIZER_ESPEAK_LIBRARY", "/env/libespeak-ng.so")
    env_cfg = build_espeak_config()
    assert env_cfg is not None
    assert env_cfg.lib_path == "/env/libespeak-ng.so"


def test_kokoro_engine_synthesizes_builtin_and_custom_bin_with_trailing_silence(
    tmp_path: Path,
) -> None:
    voices_dir = tmp_path / "voices"
    voices_dir.mkdir()

    custom_bin = voices_dir / "af_custom.bin"
    dirty_tensor = np.ones(VOICE_TENSOR_SHAPE, dtype=np.float32) * 10.0
    dirty_tensor[0, 0, 0] = np.nan
    dirty_tensor[1, 0, 1] = np.inf
    dirty_tensor[2, 0, 2] = -2.0
    custom_bin.write_bytes(dirty_tensor.tobytes())

    sleep_calls: list[float] = []
    backend = FakeKokoroBackend()
    engine = KokoroOnnxEngine(
        kokoro=backend,
        voices_dir=voices_dir,
        thermal_delay_seconds=0.05,
        sleep_fn=sleep_calls.append,
    )
    assert isinstance(engine, EngineAdapter)
    assert engine.engine_name == "kokoro-onnx"
    assert engine.device_type == "cpu"

    voices = {v.id: v for v in engine.list_voices()}
    assert "af_heart" in voices and voices["af_heart"].is_custom is False
    assert "af_custom" in voices and voices["af_custom"].is_custom is True

    # Built-in synthesis passes voice name string.
    res_builtin = engine.synthesize(text="Hello built-in.", voice_id="af_heart", lang="en-us")
    assert backend.calls[0]["voice"] == "af_heart"
    assert sleep_calls == [0.05]

    channels, sampwidth, framerate, nframes, raw_frames = _parse_wav(res_builtin.wav_bytes)
    assert channels == 1
    assert sampwidth == 2
    assert framerate == 24000
    # 0.25s audio (6000 frames) + 0.15s trailing silence (3600 frames) = 9600 frames.
    assert nframes == 9600
    samples = struct.unpack(f"<{nframes}h", raw_frames)
    assert all(s == 0 for s in samples[-3600:])
    assert any(s != 0 for s in samples[:-3600])

    # Custom .bin synthesis passes sanitized float32 (512, 1, 256) array.
    res_custom = engine.synthesize(text="Hello custom.", voice_id="af_custom", lang="en-us")
    passed_voice = backend.calls[1]["voice"]
    assert isinstance(passed_voice, np.ndarray)
    assert passed_voice.shape == VOICE_TENSOR_SHAPE
    assert passed_voice.dtype == np.float32
    assert np.all(np.isfinite(passed_voice))
    assert res_custom.sample_rate == 24000
    assert sleep_calls == [0.05, 0.05]


def test_kokoro_worker_api_guards_409_422_and_503(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def on_create() -> None:
        started.set()
        release.wait(timeout=5.0)

    backend = FakeKokoroBackend(on_create=on_create)
    engine = KokoroOnnxEngine(kokoro=backend, voices_dir=tmp_path)
    app = create_app(engine=engine, settings=WorkerSettings(engine="kokoro-onnx"))
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    health_data = health.json()
    assert health_data["engine"] == "kokoro-onnx"
    voice = health_data["voices"][0]

    # 409 on hash mismatch.
    resp_409 = client.post(
        "/v1/synthesize",
        json={
            "text": "Hash check.",
            "voice_id": voice["id"],
            "voice_hash": "f" * 64,
            "lang": voice["lang"],
            "speed": 1.0,
        },
    )
    assert resp_409.status_code == 409

    # 422 on empty text and unknown voice.
    resp_empty = client.post(
        "/v1/synthesize",
        json={
            "text": "   ",
            "voice_id": voice["id"],
            "voice_hash": voice["voice_hash"],
            "lang": voice["lang"],
            "speed": 1.0,
        },
    )
    assert resp_empty.status_code == 422

    resp_unknown = client.post(
        "/v1/synthesize",
        json={
            "text": "Valid text",
            "voice_id": "unknown_voice",
            "voice_hash": voice["voice_hash"],
            "lang": "en-us",
            "speed": 1.0,
        },
    )
    assert resp_unknown.status_code == 422

    # 503 on concurrent request.
    payload = {
        "text": "Concurrency lock test.",
        "voice_id": voice["id"],
        "voice_hash": voice["voice_hash"],
        "lang": voice["lang"],
        "speed": 1.0,
    }
    first_result: list[tuple[int, str, str]] = []

    def run_first() -> None:
        r = client.post("/v1/synthesize", json=payload)
        first_result.append(
            (
                r.status_code,
                r.headers.get("x-sample-rate", ""),
                r.headers.get("x-duration-seconds", ""),
            )
        )

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(timeout=5.0)

    try:
        resp_503 = client.post("/v1/synthesize", json=payload)
        assert resp_503.status_code == 503
    finally:
        release.set()
        thread.join(timeout=5.0)

    assert len(first_result) == 1
    assert first_result[0][0] == 200
    assert first_result[0][1] == "24000"
    assert float(first_result[0][2]) == pytest.approx(0.40, abs=0.02)
