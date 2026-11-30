from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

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

    _mount_spa(app, resolved_settings.web_dist_dir)

    return app


def _mount_spa(app: FastAPI, web_dist_dir: Path | None) -> None:
    if web_dist_dir is None:
        return

    dist_dir = web_dist_dir.resolve()
    index_html = dist_dir / "index.html"
    if not index_html.is_file():
        return

    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa-assets")

    async def spa_404_handler(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        normalized = request.url.path.strip("/")
        top_segment = normalized.split("/", 1)[0] if normalized else ""

        if request.method in {"GET", "HEAD"} and top_segment not in {"api", "assets"}:
            if normalized:
                candidate = (dist_dir / normalized).resolve()
                if candidate.is_relative_to(dist_dir) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_html)

        return await http_exception_handler(request, exc)

    app.add_exception_handler(404, spa_404_handler)


app = create_app()
