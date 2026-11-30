from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from homeros_hub.db.models import Chapter, Chunk, Job, Worker
from homeros_hub.ingestion.pdf_parser import VALID_PDF_MODES
from homeros_hub.ingestion.router import IngestionError, detect_source_format, ingest_document
from homeros_hub.orchestration.dispatcher import (
    HybridDispatcher,
    JobNotFoundError,
    JobStateConflictError,
)

router = APIRouter(prefix="/api/v1", tags=["jobs"])

_SLUG_INVALID_RE = re.compile(r"[^a-z0-9]+")
_FILENAME_INVALID_RE = re.compile(r"[^A-Za-z0-9._-]+")
VALID_EXECUTION_MODES = frozenset({"dedicated", "distributed"})


def _slugify(value: str, *, fallback: str = "item") -> str:
    lowered = value.strip().lower()
    cleaned = _SLUG_INVALID_RE.sub("-", lowered).strip("-")
    return cleaned[:80] or fallback


def _clean_title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    spaced = re.sub(r"[_-]+", " ", stem).strip()
    return spaced or "Untitled"


def _sanitize_filename(filename: str) -> str:
    normalized = filename.replace("\\", "/").replace("\x00", "")
    base = Path(normalized).name.strip()
    cleaned = _FILENAME_INVALID_RE.sub("_", base).lstrip(".")
    if not cleaned or cleaned in {".", ".."}:
        return "document.txt"
    if len(cleaned) > 200:
        path_obj = Path(cleaned)
        suffix = path_obj.suffix[:20]
        stem = path_obj.stem[: max(1, 200 - len(suffix))]
        cleaned = f"{stem}{suffix}"
    return cleaned


def _lookup_voice_name(
    session: Session,
    *,
    engine: str,
    voice_id: str,
    voice_hash: str,
) -> str:
    workers = list(session.scalars(select(Worker)))
    for worker in workers:
        if worker.engine != engine:
            continue
        try:
            voices = json.loads(worker.voices_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(voices, list):
            continue
        for voice in voices:
            if (
                isinstance(voice, dict)
                and voice.get("id") == voice_id
                and voice.get("voice_hash") == voice_hash
            ):
                name = voice.get("name")
                if isinstance(name, str) and name.strip():
                    return name.strip()
    return voice_id


class ChapterRead(BaseModel):
    id: str
    chapter_index: int
    title: str
    status: str
    master_path: str | None
    duration_seconds: float | None
    total_chunks: int
    completed_chunks: int


class JobRead(BaseModel):
    id: str
    title: str
    slug: str
    category: str
    source_filename: str
    source_format: str
    pdf_mode: str | None
    engine: str
    voice_id: str
    voice_name: str
    voice_hash: str
    speed: float
    execution_mode: str
    target_worker_id: str | None
    status: str
    error_message: str | None
    total_chapters: int
    completed_chapters: int
    total_chunks: int
    completed_chunks: int
    progress_percent: float
    current_chapter_index: int | None
    current_chapter_percent: float
    active_worker_names: list[str]
    duration_seconds: float | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class JobDetailRead(JobRead):
    chapters: list[ChapterRead]


def _serialize_chapter(chapter: Chapter) -> ChapterRead:
    return ChapterRead(
        id=chapter.id,
        chapter_index=chapter.chapter_index,
        title=chapter.title,
        status=chapter.status,
        master_path=chapter.master_path,
        duration_seconds=chapter.duration_seconds,
        total_chunks=chapter.total_chunks,
        completed_chunks=chapter.completed_chunks,
    )


def _serialize_job(
    job: Job,
    *,
    chapters: list[Chapter],
    active_worker_names: list[str],
) -> JobRead:
    if job.status == "completed":
        progress_percent = 100.0
    elif job.total_chunks > 0:
        progress_percent = round((job.completed_chunks / job.total_chunks) * 100.0, 1)
    else:
        progress_percent = 0.0

    current_chapter: Chapter | None = None
    for ch in chapters:
        if ch.status in {"processing", "pending"}:
            current_chapter = ch
            break
    if current_chapter is None and chapters:
        current_chapter = chapters[-1]

    if current_chapter is None:
        current_chapter_index = None
        current_chapter_percent = 0.0
    else:
        current_chapter_index = current_chapter.chapter_index
        if current_chapter.status == "assembled":
            current_chapter_percent = 100.0
        elif current_chapter.total_chunks > 0:
            current_chapter_percent = round(
                (current_chapter.completed_chunks / current_chapter.total_chunks) * 100.0, 1
            )
        else:
            current_chapter_percent = 0.0

    return JobRead(
        id=job.id,
        title=job.title,
        slug=job.slug,
        category=job.category,
        source_filename=job.source_filename,
        source_format=job.source_format,
        pdf_mode=job.pdf_mode,
        engine=job.engine,
        voice_id=job.voice_id,
        voice_name=job.voice_name,
        voice_hash=job.voice_hash,
        speed=job.speed,
        execution_mode=job.execution_mode,
        target_worker_id=job.target_worker_id,
        status=job.status,
        error_message=job.error_message,
        total_chapters=job.total_chapters,
        completed_chapters=job.completed_chapters,
        total_chunks=job.total_chunks,
        completed_chunks=job.completed_chunks,
        progress_percent=progress_percent,
        current_chapter_index=current_chapter_index,
        current_chapter_percent=current_chapter_percent,
        active_worker_names=active_worker_names,
        duration_seconds=job.duration_seconds,
        created_at=job.created_at,
        updated_at=job.updated_at,
        completed_at=job.completed_at,
    )


def _get_active_worker_names(session: Session, job_id: str) -> list[str]:
    names = list(
        session.scalars(
            select(Worker.name)
            .join(Chunk, Chunk.worker_id == Worker.id)
            .where(Chunk.job_id == job_id, Chunk.status == "leased")
            .distinct()
        )
    )
    return sorted(names)


@router.post("/jobs", response_model=JobDetailRead, status_code=status.HTTP_201_CREATED)
async def create_job(
    request: Request,
    file: Annotated[UploadFile, File()],
    voice_id: Annotated[str, Form()],
    voice_hash: Annotated[str, Form()],
    engine: Annotated[str, Form()],
    title: Annotated[str | None, Form()] = None,
    category: Annotated[str, Form()] = "books",
    speed: Annotated[float, Form()] = 1.0,
    execution_mode: Annotated[str, Form()] = "dedicated",
    target_worker_id: Annotated[str | None, Form()] = None,
    pdf_mode: Annotated[str | None, Form()] = None,
) -> JobDetailRead:
    resolved_execution_mode = execution_mode.strip().lower()
    if resolved_execution_mode not in VALID_EXECUTION_MODES:
        supported = ", ".join(sorted(VALID_EXECUTION_MODES))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported execution_mode '{execution_mode}'. Supported modes: {supported}.",
        )

    if speed <= 0.0 or speed > 4.0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Speed must be greater than 0.0 and at most 4.0.",
        )

    cleaned_voice_id = voice_id.strip()
    cleaned_voice_hash = voice_hash.strip()
    cleaned_engine = engine.strip()
    if not cleaned_voice_id or not cleaned_voice_hash or not cleaned_engine:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="engine, voice_id, and voice_hash are required.",
        )

    original_filename = _sanitize_filename(file.filename or "")
    content = await file.read()

    resolved_title = (title or "").strip() or _clean_title_from_filename(original_filename)
    resolved_slug = _slugify(resolved_title, fallback="audiobook")
    resolved_category = _slugify(category, fallback="books")

    try:
        source_format = detect_source_format(original_filename)
        resolved_pdf_mode: str | None = None
        if source_format == "pdf":
            resolved_pdf_mode = (pdf_mode or "standard").strip().lower()
            if resolved_pdf_mode not in VALID_PDF_MODES:
                supported = ", ".join(sorted(VALID_PDF_MODES))
                raise IngestionError(
                    f"Unsupported pdf_mode '{pdf_mode}'. Supported modes: {supported}."
                )
        ingested_chapters = ingest_document(
            filename=original_filename,
            content=content,
            fallback_title=resolved_title,
            pdf_mode=resolved_pdf_mode,
        )
    except IngestionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    session_factory = request.app.state.session_factory
    data_dir: Path = request.app.state.settings.data_dir.resolve()
    normalized_target_worker_id = (
        ((target_worker_id or "").strip() or None)
        if resolved_execution_mode == "dedicated"
        else None
    )

    job_id = str(uuid4())
    with session_factory() as session:
        if normalized_target_worker_id is not None:
            worker = session.get(Worker, normalized_target_worker_id)
            if worker is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Target worker {normalized_target_worker_id!r} not found.",
                )

        voice_name = _lookup_voice_name(
            session,
            engine=cleaned_engine,
            voice_id=cleaned_voice_id,
            voice_hash=cleaned_voice_hash,
        )

        total_chunks = sum(len(ch.chunks) for ch in ingested_chapters)
        job = Job(
            id=job_id,
            title=resolved_title,
            slug=resolved_slug,
            category=resolved_category,
            source_filename=original_filename,
            source_format=source_format,
            pdf_mode=resolved_pdf_mode,
            engine=cleaned_engine,
            voice_id=cleaned_voice_id,
            voice_name=voice_name,
            voice_hash=cleaned_voice_hash,
            speed=speed,
            execution_mode=resolved_execution_mode,
            target_worker_id=normalized_target_worker_id,
            status="queued",
            total_chapters=len(ingested_chapters),
            completed_chapters=0,
            total_chunks=total_chunks,
            completed_chunks=0,
        )
        session.add(job)
        session.flush()

        created_chapters: list[Chapter] = []
        for chapter_idx, ingested_chapter in enumerate(ingested_chapters, start=1):
            chapter = Chapter(
                job_id=job.id,
                chapter_index=chapter_idx,
                title=ingested_chapter.title,
                status="pending",
                total_chunks=len(ingested_chapter.chunks),
                completed_chunks=0,
            )
            session.add(chapter)
            session.flush()
            created_chapters.append(chapter)

            for chunk_idx, chunk_text in enumerate(ingested_chapter.chunks):
                session.add(
                    Chunk(
                        job_id=job.id,
                        chapter_id=chapter.id,
                        chunk_index=chunk_idx,
                        text=chunk_text,
                        status="pending",
                    )
                )

        upload_dir = (data_dir / "uploads" / job.id).resolve()
        upload_dir.mkdir(parents=True, exist_ok=True)
        upload_path = (upload_dir / original_filename).resolve()
        if upload_path.parent != upload_dir or not upload_path.is_relative_to(upload_dir):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid upload filename.",
            )
        upload_path.write_bytes(content)

        session.commit()
        session.refresh(job)

        base = _serialize_job(job, chapters=created_chapters, active_worker_names=[])
        detail = JobDetailRead(
            **base.model_dump(),
            chapters=[_serialize_chapter(ch) for ch in created_chapters],
        )

    dispatcher = getattr(request.app.state, "dispatcher", None)
    if dispatcher is not None:
        dispatcher.notify()

    return detail


@router.get("/jobs", response_model=list[JobRead])
def list_jobs(
    request: Request,
    category: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[JobRead]:
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        stmt = select(Job).options(selectinload(Job.chapters)).order_by(Job.created_at.desc())
        if category:
            stmt = stmt.where(Job.category == _slugify(category, fallback=category))
        if status_filter:
            statuses = [item.strip() for item in status_filter.split(",") if item.strip()]
            if statuses:
                stmt = stmt.where(Job.status.in_(statuses))

        jobs = list(session.scalars(stmt))
        return [
            _serialize_job(
                job,
                chapters=job.chapters,
                active_worker_names=_get_active_worker_names(session, job.id),
            )
            for job in jobs
        ]


@router.get("/jobs/{job_id}", response_model=JobDetailRead)
def get_job(job_id: str, request: Request) -> JobDetailRead:
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        job = session.scalar(
            select(Job).options(selectinload(Job.chapters)).where(Job.id == job_id)
        )
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Job {job_id!r} not found.",
            )
        base = _serialize_job(
            job,
            chapters=job.chapters,
            active_worker_names=_get_active_worker_names(session, job.id),
        )
        return JobDetailRead(
            **base.model_dump(),
            chapters=[_serialize_chapter(ch) for ch in job.chapters],
        )


@router.post("/jobs/{job_id}/cancel", response_model=JobDetailRead)
def cancel_job(job_id: str, request: Request) -> JobDetailRead:
    dispatcher: HybridDispatcher = request.app.state.dispatcher
    try:
        dispatcher.cancel_job(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except JobStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return get_job(job_id, request)


@router.post("/jobs/{job_id}/retry", response_model=JobDetailRead)
def retry_job(job_id: str, request: Request) -> JobDetailRead:
    dispatcher: HybridDispatcher = request.app.state.dispatcher
    try:
        dispatcher.retry_job(job_id)
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except JobStateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return get_job(job_id, request)
