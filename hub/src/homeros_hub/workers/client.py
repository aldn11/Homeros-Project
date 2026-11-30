from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError


class WorkerProbeError(RuntimeError):
    """Raised when a worker health probe fails or returns invalid data."""


class WorkerSynthesisError(RuntimeError):
    """Raised when a worker synthesis request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
        transport_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.transport_error = transport_error


@dataclass(frozen=True)
class SynthesisResponse:
    wav_bytes: bytes
    sample_rate: int
    duration_seconds: float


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
        synthesize_timeout_seconds: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._synthesize_timeout_seconds = synthesize_timeout_seconds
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
        normalized = normalize_base_url(base_url)
        url = f"{normalized}/v1/synthesize"
        payload = {
            "text": text,
            "voice_id": voice_id,
            "voice_hash": voice_hash,
            "lang": lang,
            "speed": speed,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._synthesize_timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise WorkerSynthesisError(
                f"Transport error calling worker at {url}: {exc}",
                retryable=True,
                transport_error=True,
            ) from exc

        if response.status_code != 200:
            detail = response.text.strip() or response.reason_phrase
            retryable = response.status_code >= 500 or response.status_code == 429
            raise WorkerSynthesisError(
                f"Worker at {url} returned HTTP {response.status_code}: {detail}",
                status_code=response.status_code,
                retryable=retryable,
            )

        if not response.content:
            raise WorkerSynthesisError(
                f"Worker at {url} returned an empty audio payload.",
                status_code=200,
                retryable=True,
            )

        sample_rate_header = response.headers.get("X-Sample-Rate", "24000")
        duration_header = response.headers.get("X-Duration-Seconds", "0.0")
        try:
            sample_rate = int(sample_rate_header)
        except ValueError:
            sample_rate = 24000
        try:
            duration_seconds = float(duration_header)
        except ValueError:
            duration_seconds = 0.0

        return SynthesisResponse(
            wav_bytes=response.content,
            sample_rate=sample_rate,
            duration_seconds=duration_seconds,
        )
