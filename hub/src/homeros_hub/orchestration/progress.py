from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from homeros_hub.db.models import Chapter, Chunk, Job, Worker


@dataclass(frozen=True)
class JobProgressSnapshot:
    job_id: str
    status: str
    completed_chunks: int
    total_chunks: int
    completed_chapters: int
    total_chapters: int
    progress_percent: float
    current_chapter_index: int | None
    current_chapter_percent: float
    active_workers: list[str]
    error_message: str | None = None
    duration_seconds: float | None = None

    def to_progress_payload(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "completed_chunks": self.completed_chunks,
            "total_chunks": self.total_chunks,
            "completed_chapters": self.completed_chapters,
            "total_chapters": self.total_chapters,
            "progress_percent": self.progress_percent,
            "current_chapter_index": self.current_chapter_index,
            "current_chapter_percent": self.current_chapter_percent,
            "active_workers": list(self.active_workers),
        }

    def to_completed_payload(self) -> dict[str, object]:
        payload = self.to_progress_payload()
        payload["duration_seconds"] = self.duration_seconds
        return payload

    def to_failed_payload(self) -> dict[str, object]:
        payload = self.to_progress_payload()
        payload["error_message"] = self.error_message
        return payload


def get_active_worker_names(session: Session, job_id: str) -> list[str]:
    names = list(
        session.scalars(
            select(Worker.name)
            .join(Chunk, Chunk.worker_id == Worker.id)
            .where(Chunk.job_id == job_id, Chunk.status == "leased")
            .distinct()
        )
    )
    return sorted(names)


def compute_job_progress(
    job: Job,
    *,
    chapters: list[Chapter],
    active_workers: list[str],
) -> JobProgressSnapshot:
    if job.status == "completed":
        progress_percent = 100.0
    elif job.total_chunks > 0:
        progress_percent = round((job.completed_chunks / job.total_chunks) * 100.0, 1)
    else:
        progress_percent = 0.0

    ordered_chapters = sorted(chapters, key=lambda ch: ch.chapter_index)
    current_chapter: Chapter | None = None
    for ch in ordered_chapters:
        if ch.status != "assembled":
            current_chapter = ch
            break
    if current_chapter is None and ordered_chapters:
        current_chapter = ordered_chapters[-1]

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

    return JobProgressSnapshot(
        job_id=job.id,
        status=job.status,
        completed_chunks=job.completed_chunks,
        total_chunks=job.total_chunks,
        completed_chapters=job.completed_chapters,
        total_chapters=job.total_chapters,
        progress_percent=progress_percent,
        current_chapter_index=current_chapter_index,
        current_chapter_percent=current_chapter_percent,
        active_workers=list(active_workers),
        error_message=job.error_message,
        duration_seconds=job.duration_seconds,
    )


def build_job_progress_snapshot(session: Session, job_id: str) -> JobProgressSnapshot | None:
    job = session.get(Job, job_id)
    if job is None:
        return None
    chapters = list(
        session.scalars(
            select(Chapter).where(Chapter.job_id == job_id).order_by(Chapter.chapter_index.asc())
        )
    )
    active_workers = get_active_worker_names(session, job_id)
    return compute_job_progress(job, chapters=chapters, active_workers=active_workers)
