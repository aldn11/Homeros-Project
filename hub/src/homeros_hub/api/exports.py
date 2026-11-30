from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from homeros_hub.db.models import Job
from homeros_hub.orchestration.assembler import AssemblyError, export_chapters_to_wav

router = APIRouter(prefix="/api/v1", tags=["exports"])


@router.get("/jobs/{job_id}/export")
async def export_job(
    job_id: str,
    request: Request,
    export_format: str = Query(default="wav", alias="format"),
) -> FileResponse:
    normalized_format = export_format.strip().lower()
    if normalized_format != "wav":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Only 'wav' export format is supported in this milestone.",
        )

    session_factory = request.app.state.session_factory
    data_dir: Path = request.app.state.settings.data_dir.resolve()

    with session_factory() as session:
        job = session.scalar(
            select(Job).options(selectinload(Job.chapters)).where(Job.id == job_id)
        )
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Job {job_id!r} not found.",
            )
        if job.status != "completed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Job {job_id!r} is not completed yet (status={job.status!r}).",
            )

        chapter_flac_paths = [
            data_dir / ch.master_path
            for ch in sorted(job.chapters, key=lambda c: c.chapter_index)
            if ch.master_path
        ]
        if not chapter_flac_paths:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="No assembled chapter FLAC files found for this job.",
            )

        job_slug = job.slug
        job_category = job.category

    export_path = (
        data_dir
        / "library"
        / job_category
        / f"{job_slug}_{job_id[:8]}"
        / "exports"
        / f"{job_slug}.wav"
    )

    export_locks: dict[tuple[str, str], asyncio.Lock] = request.app.state.export_locks
    lock_key = (job_id, normalized_format)
    lock = export_locks.setdefault(lock_key, asyncio.Lock())

    async with lock:
        if not export_path.exists() or export_path.stat().st_size == 0:
            try:
                await export_chapters_to_wav(
                    chapter_flac_paths=chapter_flac_paths,
                    output_wav_path=export_path,
                )
            except AssemblyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Failed to build WAV export: {exc}",
                ) from exc

    return FileResponse(
        path=export_path,
        media_type="audio/wav",
        filename=f"{job_slug}.wav",
    )
