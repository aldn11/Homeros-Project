from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, field_validator
from sqlalchemy import select

from homeros_hub.db.models import Worker
from homeros_hub.workers.client import WorkerVoice, normalize_base_url

router = APIRouter(prefix="/api/v1", tags=["workers"])


class WorkerCreate(BaseModel):
    name: str
    base_url: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Worker name must not be empty.")
        return cleaned

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        return normalize_base_url(value)


class WorkerRead(BaseModel):
    id: str
    name: str
    base_url: str
    is_local: bool
    status: str
    engine: str | None
    device_type: str
    voices: list[WorkerVoice]
    last_seen_at: datetime | None
    created_at: datetime


class AggregatedVoice(BaseModel):
    engine: str
    voice_id: str
    name: str
    lang: str
    voice_hash: str
    is_custom: bool
    worker_ids: list[str]
    worker_count: int


def _parse_voices(voices_json: str) -> list[WorkerVoice]:
    try:
        raw = json.loads(voices_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(raw, list):
        return []
    parsed: list[WorkerVoice] = []
    for item in raw:
        try:
            parsed.append(WorkerVoice.model_validate(item))
        except Exception:
            continue
    return parsed


def _serialize_worker(worker: Worker) -> WorkerRead:
    return WorkerRead(
        id=worker.id,
        name=worker.name,
        base_url=worker.base_url,
        is_local=worker.is_local,
        status=worker.status,
        engine=worker.engine,
        device_type=worker.device_type,
        voices=_parse_voices(worker.voices_json),
        last_seen_at=worker.last_seen_at,
        created_at=worker.created_at,
    )


@router.get("/workers", response_model=list[WorkerRead])
def list_workers(request: Request) -> list[WorkerRead]:
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        workers = list(
            session.scalars(
                select(Worker).order_by(Worker.is_local.desc(), Worker.created_at.asc())
            )
        )
    return [_serialize_worker(worker) for worker in workers]


@router.post("/workers", response_model=WorkerRead, status_code=status.HTTP_201_CREATED)
async def register_worker(payload: WorkerCreate, request: Request) -> WorkerRead:
    session_factory = request.app.state.session_factory
    monitor = request.app.state.worker_monitor

    with session_factory() as session:
        existing = session.scalar(select(Worker).where(Worker.base_url == payload.base_url))
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A worker with base_url {payload.base_url!r} is already registered.",
            )

        worker = Worker(
            name=payload.name,
            base_url=payload.base_url,
            is_local=False,
            status="offline",
        )
        session.add(worker)
        session.commit()
        worker_id = worker.id

    probed = await monitor.probe_and_update_worker(worker_id)
    if probed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Registered worker could not be loaded.",
        )
    return _serialize_worker(probed)


@router.delete("/workers/{worker_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_worker(worker_id: str, request: Request) -> Response:
    session_factory = request.app.state.session_factory
    settings = request.app.state.settings
    local_runner = request.app.state.local_worker_runner

    with session_factory() as session:
        worker = session.get(Worker, worker_id)
        if worker is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Worker {worker_id!r} not found.",
            )

        local_active = (
            worker.is_local
            and (
                settings.local_worker_enabled
                or (local_runner is not None and local_runner.is_running)
                or worker.status in {"online", "busy"}
            )
        )
        if local_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot delete an active local worker while enabled.",
            )

        session.delete(worker)
        session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/voices", response_model=list[AggregatedVoice])
def list_voices(request: Request) -> list[AggregatedVoice]:
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        online_workers = list(
            session.scalars(
                select(Worker).where(Worker.status.in_(("online", "busy")))
            )
        )

    catalog: dict[tuple[str, str, str], dict[str, object]] = {}
    for worker in online_workers:
        if not worker.engine:
            continue
        for voice in _parse_voices(worker.voices_json):
            key = (worker.engine, voice.id, voice.voice_hash)
            entry = catalog.get(key)
            if entry is None:
                catalog[key] = {
                    "engine": worker.engine,
                    "voice_id": voice.id,
                    "name": voice.name,
                    "lang": voice.lang,
                    "voice_hash": voice.voice_hash,
                    "is_custom": voice.is_custom,
                    "worker_ids": [worker.id],
                }
            else:
                worker_ids = entry["worker_ids"]
                assert isinstance(worker_ids, list)
                if worker.id not in worker_ids:
                    worker_ids.append(worker.id)

    aggregated = [
        AggregatedVoice(
            engine=str(entry["engine"]),
            voice_id=str(entry["voice_id"]),
            name=str(entry["name"]),
            lang=str(entry["lang"]),
            voice_hash=str(entry["voice_hash"]),
            is_custom=bool(entry["is_custom"]),
            worker_ids=list(entry["worker_ids"]),  # type: ignore[arg-type]
            worker_count=len(entry["worker_ids"]),  # type: ignore[arg-type]
        )
        for entry in catalog.values()
    ]
    aggregated.sort(key=lambda item: (item.engine, not item.is_custom, item.name, item.voice_id))
    return aggregated
