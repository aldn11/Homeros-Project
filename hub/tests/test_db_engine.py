from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from homeros_hub.db.engine import create_db_engine


def test_sqlite_engine_enables_required_pragmas(tmp_path: Path) -> None:
    db_path = tmp_path / "test_homeros.db"
    engine = create_db_engine(f"sqlite:///{db_path}")

    try:
        with engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar_one()

        assert str(journal_mode).lower() == "wal"
        assert foreign_keys == 1
        assert busy_timeout == 5000
    finally:
        engine.dispose()


def test_alembic_initial_setup_runs_cleanly(tmp_path: Path) -> None:
    hub_root = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic.db"
    alembic_cfg = Config(str(hub_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(hub_root / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info(workers);")).fetchall()
            }
        assert columns == {
            "id",
            "name",
            "base_url",
            "is_local",
            "status",
            "engine",
            "device_type",
            "voices_json",
            "last_seen_at",
            "created_at",
        }
    finally:
        engine.dispose()
