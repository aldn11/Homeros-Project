from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.main import create_app


def test_hub_health_endpoint(tmp_path: Path) -> None:
    settings = HubSettings(data_dir=tmp_path)
    app = create_app(settings=settings)
    client = TestClient(app)

    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "homeros-hub",
        "version": "0.1.0",
        "database": "ok",
    }
    app.state.engine.dispose()
