from __future__ import annotations

from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError


class WorkerProbeError(RuntimeError):
    """Raised when a worker health probe fails or returns invalid data."""


class WorkerVoice(BaseModel):
    id: str
    name: str
    lang: str
    voice_hash: str
    is_custom: bool = False


class WorkerHealth(BaseModel):
    status: str
    busy: bool = False
    engine: str
    engine_version: str | None = None
    device_type: str = "unknown"
    sample_rate: int | None = None
    voices: list[WorkerVoice] = Field(default_factory=list)


def normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Worker base_url must be a valid http:// or https:// URL.")
    return cleaned


class WorkerClient:
    def __init__(
        self,
        *,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    async def probe_health(self, base_url: str) -> WorkerHealth:
        normalized = normalize_base_url(base_url)
        url = f"{normalized}/health"
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise WorkerProbeError(f"Failed to probe worker at {url}: {exc}") from exc

        try:
            health = WorkerHealth.model_validate(payload)
        except ValidationError as exc:
            raise WorkerProbeError(f"Invalid health payload from {url}: {exc}") from exc

        if health.status != "ok":
            raise WorkerProbeError(f"Worker at {url} reported status={health.status!r}")

        return health
