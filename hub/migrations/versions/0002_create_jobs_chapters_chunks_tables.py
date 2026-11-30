"""create jobs, chapters, and chunks tables

Revision ID: 0002_create_jobs_chapters_chunks
Revises: 0001_create_workers_table
Create Date: 2026-11-30 01:07:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_create_jobs_chapters_chunks"
down_revision = "0001_create_workers_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=64), server_default="books", nullable=False),
        sa.Column("source_filename", sa.String(length=512), nullable=False),
        sa.Column("source_format", sa.String(length=16), nullable=False),
        sa.Column("pdf_mode", sa.String(length=32), nullable=True),
        sa.Column("engine", sa.String(length=128), nullable=False),
        sa.Column("voice_id", sa.String(length=255), nullable=False),
        sa.Column("voice_name", sa.String(length=255), nullable=False),
        sa.Column("voice_hash", sa.String(length=128), nullable=False),
        sa.Column("speed", sa.Float(), server_default="1.0", nullable=False),
        sa.Column(
            "execution_mode", sa.String(length=32), server_default="dedicated", nullable=False
        ),
        sa.Column("target_worker_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("total_chapters", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_chapters", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["target_worker_id"], ["workers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "chapters",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("chapter_index", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("master_path", sa.String(length=1024), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("total_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_chapters_job_id", "chapters", ["job_id"], unique=False)

    op.create_table(
        "chunks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("chapter_id", sa.String(length=36), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("worker_id", sa.String(length=36), nullable=True),
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("wav_path", sa.String(length=1024), nullable=True),
        sa.ForeignKeyConstraint(["chapter_id"], ["chapters.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["worker_id"], ["workers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_chunks_job_id", "chunks", ["job_id"], unique=False)
    op.create_index("ix_chunks_chapter_id", "chunks", ["chapter_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_chunks_chapter_id", table_name="chunks")
    op.drop_index("ix_chunks_job_id", table_name="chunks")
    op.drop_table("chunks")
    op.drop_index("ix_chapters_job_id", table_name="chapters")
    op.drop_table("chapters")
    op.drop_table("jobs")
