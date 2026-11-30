from __future__ import annotations

import threading
from dataclasses import asdict

from fastapi import FastAPI, HTTPException, Response, status
from pydantic import BaseModel, Field

from homeros_worker.config import WorkerSettings
from homeros_worker.engines.base import EngineAdapter
from homeros_worker.engines.mock import MockEngine


class SynthesizeRequest(BaseModel):
    text: str
    voice_id: str
    voice_hash: str
    lang: str = "en-us"
    speed: float = Field(default=1.0, gt=0.0, le=4.0)


def create_app(
    *,
    engine: EngineAdapter | None = None,
    settings: WorkerSettings | None = None,
) -> FastAPI:
    resolved_settings = settings or WorkerSettings()
    resolved_engine: EngineAdapter = engine or MockEngine(
        device_type=resolved_settings.device_type,
        sample_rate=resolved_settings.sample_rate,
        trailing_silence_ms=resolved_settings.trailing_silence_ms,
    )
    synthesis_lock = threading.Lock()

    app = FastAPI(title="Homeros Worker", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "busy": synthesis_lock.locked(),
            "engine": resolved_engine.engine_name,
            "engine_version": resolved_engine.engine_version,
            "device_type": resolved_engine.device_type,
            "sample_rate": resolved_engine.sample_rate,
            "voices": [asdict(v) for v in resolved_engine.list_voices()],
        }

    @app.post("/v1/synthesize")
    def synthesize(request: SynthesizeRequest) -> Response:
        if not request.text.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Text must not be empty.",
            )

        voices_by_id = {v.id: v for v in resolved_engine.list_voices()}
        voice = voices_by_id.get(request.voice_id)
        if voice is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unknown voice_id: {request.voice_id}",
            )

        if voice.voice_hash != request.voice_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="voice_hash does not match loaded voicepack.",
            )

        if not synthesis_lock.acquire(blocking=False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Worker is currently busy.",
            )

        try:
            result = resolved_engine.synthesize(
                text=request.text,
                voice_id=request.voice_id,
                lang=request.lang,
                speed=request.speed,
            )
        finally:
            synthesis_lock.release()

        return Response(
            content=result.wav_bytes,
            media_type="audio/wav",
            headers={
                "X-Sample-Rate": str(result.sample_rate),
                "X-Duration-Seconds": f"{result.duration_seconds:.2f}",
            },
        )

    return app


app = create_app()
