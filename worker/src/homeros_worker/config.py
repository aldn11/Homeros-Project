from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HOMEROS_WORKER_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8880
    engine: str = "mock"
    device_type: str = "cpu"
    sample_rate: int = 24000
    trailing_silence_ms: int = 150
