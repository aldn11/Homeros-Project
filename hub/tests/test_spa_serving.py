from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from homeros_hub.config import HubSettings
from homeros_hub.main import create_app


def _build_fake_dist(tmp_path: Path) -> Path:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><body><div id='root'>Homeros SPA</div></body></html>",
        encoding="utf-8",
    )
    (dist_dir / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('homeros');", encoding="utf-8")
    return dist_dir


def test_spa_serving_index_fallback_assets_and_api_404(tmp_path: Path) -> None:
    dist_dir = _build_fake_dist(tmp_path)
    settings = HubSettings(
        data_dir=tmp_path / "data",
        web_dist_dir=dist_dir,
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    try:
        # Root serves index.html
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "text/html" in root_resp.headers["content-type"]
        assert "Homeros SPA" in root_resp.text

        # Client-side SPA route falls back to index.html
        spa_resp = client.get("/workers")
        assert spa_resp.status_code == 200
        assert "text/html" in spa_resp.headers["content-type"]
        assert "Homeros SPA" in spa_resp.text

        # Nested SPA route falls back to index.html
        nested_resp = client.get("/library/books")
        assert nested_resp.status_code == 200
        assert "Homeros SPA" in nested_resp.text

        # Static assets under /assets/ are served directly
        asset_resp = client.get("/assets/app.js")
        assert asset_resp.status_code == 200
        assert "console.log('homeros');" in asset_resp.text

        # Missing asset under /assets/ returns 404 (not index.html)
        missing_asset = client.get("/assets/does-not-exist.js")
        assert missing_asset.status_code == 404

        # Root-level static file is served directly
        robots_resp = client.get("/robots.txt")
        assert robots_resp.status_code == 200
        assert "User-agent: *" in robots_resp.text

        # Existing API route is not shadowed and preserves method semantics
        health_resp = client.get("/api/v1/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"
        assert client.post("/api/v1/health").status_code == 405

        # Unknown /api/* routes return JSON 404 across HTTP methods (not index.html or 405)
        for method in ("GET", "POST", "DELETE"):
            api_404 = client.request(method, "/api/v1/nonexistent")
            assert api_404.status_code == 404
            assert api_404.headers["content-type"].startswith("application/json")
            assert api_404.json() == {"detail": "Not Found"}
    finally:
        app.state.engine.dispose()


def test_spa_not_mounted_when_dist_missing(tmp_path: Path) -> None:
    settings = HubSettings(
        data_dir=tmp_path / "data",
        web_dist_dir=tmp_path / "nonexistent-dist",
        worker_monitor_enabled=False,
        dispatcher_enabled=False,
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    try:
        assert client.get("/").status_code == 404
        assert client.get("/api/v1/health").status_code == 200
    finally:
        app.state.engine.dispose()
