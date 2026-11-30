from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from homeros_hub.config import HubSettings
from homeros_hub.db.engine import create_db_engine, create_session_factory


def create_app(*, settings: HubSettings | None = None) -> FastAPI:
    resolved_settings = settings or HubSettings()
    engine = create_db_engine(resolved_settings.resolved_database_url)
    session_factory = create_session_factory(engine)

    app = FastAPI(title="Homeros Hub", version="0.1.0")
    app.state.settings = resolved_settings
    app.state.engine = engine
    app.state.session_factory = session_factory

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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
