from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from homeros_hub.api.events import EventBroadcaster
from homeros_hub.db.models import Chunk, Worker
from homeros_hub.workers.client import WorkerClient, WorkerProbeError


class WorkerMonitor:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        client: WorkerClient,
        poll_interval_seconds: float = 5.0,
        event_broadcaster: EventBroadcaster | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._poll_interval_seconds = poll_interval_seconds
        self._event_broadcaster = event_broadcaster
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def _emit_worker_updated(self, worker: Worker) -> None:
        if self._event_broadcaster is None:
            return
        self._event_broadcaster.publish(
            "worker.updated",
            {
                "worker_id": worker.id,
                "status": worker.status,
                "device_type": worker.device_type,
            },
        )

    async def probe_and_update_worker(self, worker_id: str) -> Worker | None:
        with self._session_factory() as session:
            worker = session.get(Worker, worker_id)
            if worker is None:
                return None
            base_url = worker.base_url

        try:
            health = await self._client.probe_health(base_url)
        except WorkerProbeError:
            with self._session_factory() as session:
                worker = session.get(Worker, worker_id)
                if worker is None:
                    return None
                prev_status = worker.status
                worker.status = "offline"
                session.commit()
                session.refresh(worker)
                if prev_status != worker.status:
                    self._emit_worker_updated(worker)
                return worker

        voices_serialized = json.dumps([voice.model_dump() for voice in health.voices])
        with self._session_factory() as session:
            worker = session.get(Worker, worker_id)
            if worker is None:
                return None
            prev_status = worker.status
            prev_device_type = worker.device_type
            has_active_lease = (
                session.scalar(
                    select(Chunk.id)
                    .where(Chunk.worker_id == worker_id, Chunk.status == "leased")
                    .limit(1)
                )
                is not None
            )
            worker.status = "busy" if (health.busy or has_active_lease) else "online"
            worker.engine = health.engine
            worker.device_type = health.device_type or "unknown"
            worker.voices_json = voices_serialized
            worker.last_seen_at = datetime.now(UTC)
            session.commit()
            session.refresh(worker)
            if prev_status != worker.status or prev_device_type != worker.device_type:
                self._emit_worker_updated(worker)
            return worker

    async def poll_once(self) -> list[Worker]:
        with self._session_factory() as session:
            worker_ids = list(session.scalars(select(Worker.id)))

        if not worker_ids:
            return []

        results = await asyncio.gather(
            *(self.probe_and_update_worker(worker_id) for worker_id in worker_ids)
        )
        return [worker for worker in results if worker is not None]

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._poll_interval_seconds,
                )
            except TimeoutError:
                continue

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
