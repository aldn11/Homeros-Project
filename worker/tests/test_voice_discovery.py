from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from homeros_worker.voices.discovery import (
    VOICE_TENSOR_SHAPE,
    discover_voices,
    hash_voice_file,
    hash_voice_tensor,
    load_custom_bin_voice,
    sanitize_voice_tensor,
)


def test_hash_voice_file_is_deterministic_sha256(tmp_path: Path) -> None:
    sample = tmp_path / "custom_voice.bin"
    payload = b"homeros-voice-bytes-1234"
    sample.write_bytes(payload)

    expected = hashlib.sha256(payload).hexdigest()
    assert hash_voice_file(sample) == expected
    assert hash_voice_file(sample) == expected


def test_discover_voices_combines_builtin_and_custom_files(tmp_path: Path) -> None:
    voices_dir = tmp_path / "voices"
    voices_dir.mkdir()

    custom_bin = voices_dir / "af_custom_narrator.bin"
    custom_arr = np.ones(VOICE_TENSOR_SHAPE, dtype=np.float32) * 0.1
    custom_bin.write_bytes(custom_arr.tobytes())

    custom_pt = voices_dir / "bf_legacy.pt"
    custom_pt.write_bytes(b"pt-raw-bytes")

    # Non-voice files must be ignored.
    (voices_dir / "README.txt").write_text("ignore me", encoding="utf-8")

    builtin_tensor = np.linspace(-0.5, 0.5, num=512 * 256, dtype=np.float32).reshape(
        VOICE_TENSOR_SHAPE
    )
    builtins = {"af_heart": builtin_tensor}

    catalog = discover_voices(
        engine_name="kokoro-onnx",
        engine_version="1.0",
        builtin_voices=builtins,
        voices_dir=voices_dir,
    )

    by_id = {v.id: v for v in catalog.voices}
    assert set(by_id.keys()) == {"af_heart", "af_custom_narrator", "bf_legacy"}

    assert by_id["af_heart"].is_custom is False
    assert by_id["af_heart"].voice_hash == hash_voice_tensor(builtin_tensor)
    assert by_id["af_heart"].lang == "en-us"

    assert by_id["af_custom_narrator"].is_custom is True
    assert by_id["af_custom_narrator"].voice_hash == hash_voice_file(custom_bin)
    assert catalog.custom_paths["af_custom_narrator"] == custom_bin

    assert by_id["bf_legacy"].is_custom is True
    assert by_id["bf_legacy"].voice_hash == hash_voice_file(custom_pt)
    assert by_id["bf_legacy"].lang == "en-gb"
    assert catalog.custom_paths["bf_legacy"] == custom_pt


def test_sanitize_voice_tensor_removes_nan_inf_and_normalizes_std() -> None:
    rng = np.random.default_rng(42)
    raw = (rng.standard_normal(VOICE_TENSOR_SHAPE) * 50.0).astype(np.float32)
    raw[0, 0, 0] = np.nan
    raw[1, 0, 1] = np.inf
    raw[2, 0, 2] = -np.inf

    sanitized = sanitize_voice_tensor(raw)
    assert sanitized.shape == VOICE_TENSOR_SHAPE
    assert sanitized.dtype == np.float32
    assert np.all(np.isfinite(sanitized))
    assert float(np.std(sanitized)) == pytest.approx(1.0, abs=1e-3)


def test_sanitize_voice_tensor_handles_all_zero_tensor_without_nan() -> None:
    zeros = np.zeros(VOICE_TENSOR_SHAPE, dtype=np.float32)
    sanitized = sanitize_voice_tensor(zeros)
    assert sanitized.shape == VOICE_TENSOR_SHAPE
    assert sanitized.dtype == np.float32
    assert np.all(np.isfinite(sanitized))
    assert np.all(sanitized == 0.0)


def test_load_custom_bin_voice_validates_shape_and_sanitizes(tmp_path: Path) -> None:
    bin_path = tmp_path / "en_custom.bin"
    raw = np.full(VOICE_TENSOR_SHAPE, 2.0, dtype=np.float32)
    raw[0, 0, 0] = np.nan
    raw[10, 0, 5] = np.inf
    raw[20, 0, 7] = -5.0
    bin_path.write_bytes(raw.tobytes())

    loaded = load_custom_bin_voice(bin_path)
    assert loaded.shape == VOICE_TENSOR_SHAPE
    assert loaded.dtype == np.float32
    assert np.all(np.isfinite(loaded))

    bad_path = tmp_path / "corrupt.bin"
    bad_path.write_bytes(b"too-short")
    with pytest.raises(ValueError, match="expected"):
        load_custom_bin_voice(bad_path)
