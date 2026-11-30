from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from homeros_hub.api.events import EventBroadcaster
from homeros_hub.api.events import router as events_router
from homeros_hub.api.exports import router as exports_router
from homeros_hub.api.jobs import router as jobs_router
from homeros_hub.api.workers import router as workers_router
from homeros_hub.config import HubSettings
from homeros_hub.db import models as _models  # noqa: F401
from homeros_hub.db.engine import Base, create_db_engine, create_session_factory
from homeros_hub.export.transcoder import Transcoder
from homeros_hub.orchestration.dispatcher import HybridDispatcher
from homeros_hub.workers.client import WorkerClient
from homeros_hub.workers.local_runner import LocalWorkerRunner
from homeros_hub.workers.monitor import WorkerMonitor


def create_app(
    *,
    settings: HubSettings | None = None,
    worker_client: WorkerClient | None = None,
    local_worker_runner: LocalWorkerRunner | None = None,
) -> FastAPI:
    resolved_settings = settings or HubSettings()
    engine = create_db_engine(resolved_settings.resolved_database_url)
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    resolved_client = worker_client or WorkerClient(
        timeout_seconds=resolved_settings.worker_health_timeout_seconds,
        synthesize_timeout_seconds=resolved_settings.worker_synthesize_timeout_seconds,
    )
    event_broadcaster = EventBroadcaster()
    monitor = WorkerMonitor(
        session_factory=session_factory,
        client=resolved_client,
        poll_interval_seconds=resolved_settings.worker_poll_interval_seconds,
        event_broadcaster=event_broadcaster,
    )
    dispatcher = HybridDispatcher(
        session_factory=session_factory,
        worker_client=resolved_client,
        data_dir=resolved_settings.data_dir,
        poll_interval_seconds=resolved_settings.dispatcher_poll_interval_seconds,
        lease_seconds=resolved_settings.chunk_lease_seconds,
        reaper_interval_seconds=resolved_settings.lease_reaper_interval_seconds,
        max_retries=resolved_settings.chunk_max_retries,
        event_broadcaster=event_broadcaster,
    )
    transcoder = Transcoder(
        session_factory=session_factory,
        data_dir=resolved_settings.data_dir,
    )
    runner = local_worker_runner
    if runner is None and resolved_settings.local_worker_enabled:
        runner = LocalWorkerRunner(
            host=resolved_settings.local_worker_host,
            port=resolved_settings.local_worker_port,
            name=resolved_settings.local_worker_name,
            engine=resolved_settings.local_worker_engine,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        dispatcher.recover_on_startup()
        if resolved_settings.local_worker_enabled and runner is not None:
            runner.start(session_factory)
        if resolved_settings.worker_monitor_enabled:
            monitor.start()
        if resolved_settings.dispatcher_enabled:
            dispatcher.start()
            dispatcher.notify()
        try:
            yield
        finally:
            event_broadcaster.close()
            await dispatcher.stop()
            await monitor.stop()
            if runner is not None:
                runner.stop()

    app = FastAPI(title="Homeros Hub", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.worker_client = resolved_client
    app.state.event_broadcaster = event_broadcaster
    app.state.worker_monitor = monitor
    app.state.dispatcher = dispatcher
    app.state.transcoder = transcoder
    app.state.local_worker_runner = runner

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(workers_router)
    app.include_router(jobs_router)
    app.include_router(exports_router)
    app.include_router(events_router)

    @app.get("/api/v1/health")
    def health() -> dict[str, str]:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {
            "status": "ok",
            "service": "homeros-hub",
            "version": "0.1.0",
            "database": "ok",
        }

    return app


app = create_app()
