from __future__ import annotations

from pathlib import Path

import httpx

from homeros_hub.config import HubSettings
from homeros_hub.main import create_app
from homeros_hub.workers.client import WorkerClient
from homeros_worker.engines.mock import MockEngine
from homeros_worker.main import create_app as create_worker_app


def make_mock_worker_client(engine: MockEngine | None = None) -> WorkerClient:
    """Create an in-process ASGI WorkerClient backed by a MockEngine worker app."""
    worker_app = create_worker_app(engine=engine or MockEngine())
    transport = httpx.ASGITransport(app=worker_app)
    return WorkerClient(transport=transport)


def make_hub_app(
    tmp_path: Path,
    *,
    worker_client: WorkerClient | None = None,
    dispatcher_enabled: bool = True,
    worker_monitor_enabled: bool = False,
    dispatcher_poll_interval_seconds: float = 0.05,
    worker_poll_interval_seconds: float = 5.0,
):
    """Create a configured Hub FastAPI app rooted in tmp_path."""
    settings = HubSettings(
        data_dir=tmp_path,
        worker_monitor_enabled=worker_monitor_enabled,
        dispatcher_enabled=dispatcher_enabled,
        dispatcher_poll_interval_seconds=dispatcher_poll_interval_seconds,
        worker_poll_interval_seconds=worker_poll_interval_seconds,
    )
    return create_app(settings=settings, worker_client=worker_client)
