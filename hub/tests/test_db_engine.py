from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from homeros_hub.db import models as _models  # noqa: F401
from homeros_hub.db.engine import Base, create_db_engine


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


def test_alembic_schema_matches_orm_metadata(tmp_path: Path) -> None:
    hub_root = Path(__file__).resolve().parents[1]
    alembic_db = tmp_path / "alembic_parity.db"
    orm_db = tmp_path / "orm_parity.db"

    alembic_cfg = Config(str(hub_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(hub_root / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{alembic_db}")
    command.upgrade(alembic_cfg, "head")

    alembic_engine = create_db_engine(f"sqlite:///{alembic_db}")
    orm_engine = create_db_engine(f"sqlite:///{orm_db}")
    try:
        Base.metadata.create_all(orm_engine)

        alembic_inspector = inspect(alembic_engine)
        orm_inspector = inspect(orm_engine)

        alembic_tables = sorted(
            t for t in alembic_inspector.get_table_names() if t != "alembic_version"
        )
        orm_tables = sorted(orm_inspector.get_table_names())
        assert alembic_tables == orm_tables

        for table in orm_tables:
            alembic_cols = {
                c["name"]: (str(c["type"]), c["nullable"])
                for c in alembic_inspector.get_columns(table)
            }
            orm_cols = {
                c["name"]: (str(c["type"]), c["nullable"]) for c in orm_inspector.get_columns(table)
            }
            assert alembic_cols == orm_cols, f"Column mismatch in table {table!r}"

            alembic_indexes = sorted(
                (idx["name"], tuple(idx["column_names"]), bool(idx["unique"]))
                for idx in alembic_inspector.get_indexes(table)
            )
            orm_indexes = sorted(
                (idx["name"], tuple(idx["column_names"]), bool(idx["unique"]))
                for idx in orm_inspector.get_indexes(table)
            )
            assert alembic_indexes == orm_indexes, f"Index mismatch in table {table!r}"

            alembic_fks = sorted(
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk.get("options", {}).get("ondelete"),
                )
                for fk in alembic_inspector.get_foreign_keys(table)
            )
            orm_fks = sorted(
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                    fk.get("options", {}).get("ondelete"),
                )
                for fk in orm_inspector.get_foreign_keys(table)
            )
            assert alembic_fks == orm_fks, f"Foreign key mismatch in table {table!r}"
    finally:
        alembic_engine.dispose()
        orm_engine.dispose()


def test_alembic_uses_homeros_data_dir_when_sqlalchemy_url_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub_root = Path(__file__).resolve().parents[1]
    custom_data_dir = tmp_path / "custom_data"
    custom_data_dir.mkdir()
    monkeypatch.setenv("HOMEROS_DATA_DIR", str(custom_data_dir))
    monkeypatch.delenv("HOMEROS_DATABASE_URL", raising=False)

    alembic_cfg = Config(str(hub_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(hub_root / "migrations"))

    command.upgrade(alembic_cfg, "head")

    expected_db = custom_data_dir / "homeros.db"
    assert expected_db.is_file()

    engine = create_db_engine(f"sqlite:///{expected_db}")
    try:
        tables = set(inspect(engine).get_table_names())
        assert {"workers", "jobs", "chapters", "chunks", "exports"}.issubset(tables)
    finally:
        engine.dispose()
