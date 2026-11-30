from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class HubSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HOMEROS_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = Field(default=Path("./data"))
    database_url: str | None = None
    web_dist_dir: Path | None = Field(default=Path("./web/dist"))
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )
    worker_poll_interval_seconds: float = 5.0
    worker_health_timeout_seconds: float = 5.0
    worker_synthesize_timeout_seconds: float = 120.0
    worker_monitor_enabled: bool = True
    dispatcher_enabled: bool = True
    dispatcher_poll_interval_seconds: float = 0.5
    chunk_lease_seconds: int = 90
    lease_reaper_interval_seconds: float = 10.0
    chunk_max_retries: int = 3
    local_worker_enabled: bool = False
    local_worker_name: str = "Local Worker"
    local_worker_host: str = "127.0.0.1"
    local_worker_port: int = 8880
    local_worker_engine: str = "kokoro-onnx"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = self.data_dir.resolve() / "homeros.db"
        return f"sqlite:///{db_path}"

    @property
    def local_worker_base_url(self) -> str:
        return f"http://{self.local_worker_host}:{self.local_worker_port}"
