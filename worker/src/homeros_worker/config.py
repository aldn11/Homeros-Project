from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HOMEROS_WORKER_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8880
    engine: str = "mock"
    device_type: str = "cpu"
    sample_rate: int = 24000
    trailing_silence_ms: int = 150

    model_path: Path | None = None
    voices_bin_path: Path | None = None
    voices_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("HOMEROS_WORKER_VOICES_DIR", "VOICES_DIR"),
    )
    omp_num_threads: int | None = Field(
        default=None,
        validation_alias=AliasChoices("HOMEROS_WORKER_OMP_NUM_THREADS", "OMP_NUM_THREADS"),
    )
    onnxruntime_num_threads: int | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "HOMEROS_WORKER_ONNXRUNTIME_NUM_THREADS",
            "ONNXRUNTIME_NUM_THREADS",
        ),
    )
    thermal_delay_seconds: float = Field(default=0.0, ge=0.0)
    espeak_library_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "HOMEROS_WORKER_ESPEAK_LIBRARY_PATH",
            "PHONEMIZER_ESPEAK_LIBRARY",
        ),
    )
    espeak_data_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "HOMEROS_WORKER_ESPEAK_DATA_PATH",
            "ESPEAK_DATA_PATH",
        ),
    )
