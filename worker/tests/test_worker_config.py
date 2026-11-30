from __future__ import annotations

import pytest

from homeros_worker.config import WorkerSettings


def test_worker_settings_coerces_empty_strings_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMP_NUM_THREADS", "")
    monkeypatch.setenv("ONNXRUNTIME_NUM_THREADS", "   ")
    monkeypatch.setenv("HOMEROS_WORKER_MODEL_PATH", "")
    monkeypatch.setenv("HOMEROS_WORKER_VOICES_BIN_PATH", " ")
    monkeypatch.setenv("HOMEROS_WORKER_VOICES_DIR", "")
    monkeypatch.setenv("PHONEMIZER_ESPEAK_LIBRARY", "")
    monkeypatch.setenv("ESPEAK_DATA_PATH", "  ")

    settings = WorkerSettings()

    assert settings.omp_num_threads is None
    assert settings.onnxruntime_num_threads is None
    assert settings.model_path is None
    assert settings.voices_bin_path is None
    assert settings.voices_dir is None
    assert settings.espeak_library_path is None
    assert settings.espeak_data_path is None


def test_worker_settings_parses_non_empty_thread_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMP_NUM_THREADS", "4")
    monkeypatch.setenv("ONNXRUNTIME_NUM_THREADS", "2")

    settings = WorkerSettings()

    assert settings.omp_num_threads == 4
    assert settings.onnxruntime_num_threads == 2
