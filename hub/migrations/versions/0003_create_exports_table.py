"""create exports table

Revision ID: 0003_create_exports_table
Revises: 0002_create_jobs_chapters_chunks
Create Date: 2026-11-30 10:10:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_create_exports_table"
down_revision = "0002_create_jobs_chapters_chunks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "exports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("format", sa.String(length=16), nullable=False),
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "format", name="uq_exports_job_id_format"),
    )
    op.create_index("ix_exports_job_id", "exports", ["job_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_exports_job_id", table_name="exports")
    op.drop_table("exports")
