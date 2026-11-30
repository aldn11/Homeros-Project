"""create workers table

Revision ID: 0001_create_workers_table
Revises:
Create Date: 2026-11-30 00:55:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_create_workers_table"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workers",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("is_local", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="offline", nullable=False),
        sa.Column("engine", sa.String(length=128), nullable=True),
        sa.Column("device_type", sa.String(length=32), server_default="unknown", nullable=False),
        sa.Column("voices_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("base_url"),
    )


def downgrade() -> None:
    op.drop_table("workers")
