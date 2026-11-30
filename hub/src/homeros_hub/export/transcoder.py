from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from homeros_hub.db.models import Export, Job
from homeros_hub.orchestration.dispatcher import JobNotFoundError, JobStateConflictError

SUPPORTED_EXPORT_FORMATS = frozenset({"mp3", "m4b", "wav"})

EXPORT_MEDIA_TYPES: dict[str, str] = {
    "mp3": "audio/mpeg",
    "m4b": "audio/mp4",
    "wav": "audio/wav",
}


class UnsupportedExportFormatError(ValueError):
    """Raised when an unsupported export format is requested."""


class TranscodeError(RuntimeError):
    """Raised when ffmpeg/ffprobe transcoding fails."""


@dataclass(frozen=True)
class ExportArtifact:
    file_path: Path
    filename: str
    media_type: str
    file_size_bytes: int
    cached: bool


@dataclass(frozen=True)
class _ChapterMaster:
    chapter_index: int
    title: str
    flac_path: Path
    duration_seconds: float | None


def _escape_concat_path(path: Path) -> str:
    resolved = str(path.resolve())
    return resolved.replace("'", "'\\''")


def _write_concat_list(paths: list[Path], list_file: Path) -> None:
    lines = [f"file '{_escape_concat_path(path)}'" for path in paths]
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _escape_ffmetadata(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\r", "")
        .replace("\n", "\\\n")
    )


def _run_subprocess(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise TranscodeError(f"Command {' '.join(cmd[:3])} failed ({result.returncode}): {stderr}")
    return result


def _probe_duration_seconds(audio_path: Path) -> float:
    result = _run_subprocess(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ]
    )
    raw = result.stdout.strip()
    try:
        duration = float(raw)
    except ValueError as exc:
        raise TranscodeError(
            f"Invalid duration reported by ffprobe for {audio_path}: {raw!r}"
        ) from exc
    if duration <= 0.0:
        raise TranscodeError(f"Audio file {audio_path} has non-positive duration ({duration}).")
    return duration


def _build_ffmetadata(*, title: str, chapters: list[_ChapterMaster]) -> str:
    lines = [
        ";FFMETADATA1",
        f"title={_escape_ffmetadata(title)}",
        f"album={_escape_ffmetadata(title)}",
        "",
    ]
    cursor_seconds = 0.0
    for chapter in chapters:
        duration = (
            chapter.duration_seconds
            if chapter.duration_seconds is not None and chapter.duration_seconds > 0.0
            else _probe_duration_seconds(chapter.flac_path)
        )
        start_ms = round(cursor_seconds * 1000)
        cursor_seconds += duration
        end_ms = max(start_ms + 1, round(cursor_seconds * 1000))
        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={start_ms}",
                f"END={end_ms}",
                f"title={_escape_ffmetadata(chapter.title)}",
                "",
            ]
        )
    return "\n".join(lines)


def _transcode_chapters_sync(
    *,
    fmt: str,
    title: str,
    chapters: list[_ChapterMaster],
    output_path: Path,
) -> Path:
    if not chapters:
        raise TranscodeError(f"Cannot export {fmt} from zero chapter FLAC files.")

    missing = [str(ch.flac_path) for ch in chapters if not ch.flac_path.exists()]
    if missing:
        raise TranscodeError(f"Missing chapter FLAC files for export: {', '.join(missing)}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_output = output_path.with_name(f".{output_path.stem}.{uuid4().hex[:8]}.tmp.{fmt}")

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".txt",
        prefix=f"homeros_{fmt}_concat_",
        delete=False,
        encoding="utf-8",
    ) as concat_tmp:
        concat_list_path = Path(concat_tmp.name)

    ffmetadata_path: Path | None = None
    try:
        _write_concat_list([ch.flac_path for ch in chapters], concat_list_path)

        if fmt == "wav":
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list_path),
                "-c:a",
                "pcm_s16le",
                "-ar",
                "24000",
                "-ac",
                "1",
                str(tmp_output),
            ]
        elif fmt == "mp3":
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list_path),
                "-c:a",
                "libmp3lame",
                "-b:a",
                "128k",
                "-ac",
                "1",
                "-metadata",
                f"title={title}",
                "-metadata",
                f"album={title}",
                str(tmp_output),
            ]
        elif fmt == "m4b":
            ffmetadata_content = _build_ffmetadata(title=title, chapters=chapters)
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".txt",
                prefix="homeros_ffmeta_",
                delete=False,
                encoding="utf-8",
            ) as meta_tmp:
                ffmetadata_path = Path(meta_tmp.name)
            ffmetadata_path.write_text(ffmetadata_content, encoding="utf-8")

            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list_path),
                "-i",
                str(ffmetadata_path),
                "-map",
                "0:a",
                "-map_metadata",
                "1",
                "-map_chapters",
                "1",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-ac",
                "1",
                "-f",
                "ipod",
                str(tmp_output),
            ]
        else:
            raise UnsupportedExportFormatError(f"Unsupported export format: {fmt!r}")

        _run_subprocess(cmd)

        if not tmp_output.exists() or tmp_output.stat().st_size == 0:
            raise TranscodeError(f"Exported {fmt.upper()} file is missing or empty: {tmp_output}")

        os.replace(tmp_output, output_path)
    finally:
        concat_list_path.unlink(missing_ok=True)
        if ffmetadata_path is not None:
            ffmetadata_path.unlink(missing_ok=True)
        tmp_output.unlink(missing_ok=True)

    return output_path


class Transcoder:
    """On-demand ffmpeg exporter with per-(job_id, format) async locking and DB/disk caching."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        data_dir: Path,
    ) -> None:
        self._session_factory = session_factory
        self._data_dir = data_dir.resolve()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _validate_within_data_dir(self, path: Path) -> Path:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._data_dir) or resolved == self._data_dir:
            raise TranscodeError(f"Resolved export path {resolved} escapes data directory.")
        return resolved

    def clear_locks_for_job(self, job_id: str) -> None:
        for key in list(self._locks.keys()):
            if key[0] == job_id and not self._locks[key].locked():
                self._locks.pop(key, None)

    async def get_or_create_export(
        self,
        *,
        job_id: str,
        export_format: str,
    ) -> ExportArtifact:
        fmt = export_format.strip().lower()
        if fmt not in SUPPORTED_EXPORT_FORMATS:
            supported = ", ".join(sorted(SUPPORTED_EXPORT_FORMATS))
            raise UnsupportedExportFormatError(
                f"Unsupported export format {export_format!r}. Supported formats: {supported}."
            )

        lock_key = (job_id, fmt)
        lock = self._locks.setdefault(lock_key, asyncio.Lock())

        async with lock:
            with self._session_factory() as session:
                job = session.scalar(
                    select(Job).options(selectinload(Job.chapters)).where(Job.id == job_id)
                )
                if job is None:
                    raise JobNotFoundError(f"Job {job_id!r} not found.")
                if job.status != "completed":
                    raise JobStateConflictError(
                        f"Job {job_id!r} is not completed yet (status={job.status!r})."
                    )

                existing_export = session.scalar(
                    select(Export).where(Export.job_id == job_id, Export.format == fmt)
                )
                if existing_export is not None:
                    cached_path = self._validate_within_data_dir(
                        self._data_dir / existing_export.file_path
                    )
                    if cached_path.is_file() and cached_path.stat().st_size > 0:
                        return ExportArtifact(
                            file_path=cached_path,
                            filename=f"{job.slug}.{fmt}",
                            media_type=EXPORT_MEDIA_TYPES[fmt],
                            file_size_bytes=cached_path.stat().st_size,
                            cached=True,
                        )

                chapters = [
                    _ChapterMaster(
                        chapter_index=ch.chapter_index,
                        title=ch.title,
                        flac_path=self._validate_within_data_dir(self._data_dir / ch.master_path),
                        duration_seconds=ch.duration_seconds,
                    )
                    for ch in sorted(job.chapters, key=lambda c: c.chapter_index)
                    if ch.master_path
                ]
                if not chapters:
                    raise TranscodeError("No assembled chapter FLAC files found for this job.")

                job_title = job.title
                job_slug = job.slug
                job_category = job.category

            export_path = self._validate_within_data_dir(
                self._data_dir
                / "library"
                / job_category
                / f"{job_slug}_{job_id[:8]}"
                / "exports"
                / f"{job_slug}.{fmt}"
            )

            await asyncio.to_thread(
                _transcode_chapters_sync,
                fmt=fmt,
                title=job_title,
                chapters=chapters,
                output_path=export_path,
            )

            file_size = export_path.stat().st_size
            rel_path = export_path.relative_to(self._data_dir).as_posix()
            now = datetime.now(UTC)

            with self._session_factory() as session:
                job_still_exists = session.get(Job, job_id)
                if job_still_exists is None:
                    export_path.unlink(missing_ok=True)
                    raise JobNotFoundError(f"Job {job_id!r} was deleted during export.")

                row = session.scalar(
                    select(Export).where(Export.job_id == job_id, Export.format == fmt)
                )
                if row is None:
                    session.add(
                        Export(
                            job_id=job_id,
                            format=fmt,
                            file_path=rel_path,
                            file_size_bytes=file_size,
                            created_at=now,
                        )
                    )
                else:
                    row.file_path = rel_path
                    row.file_size_bytes = file_size
                    row.created_at = now
                session.commit()

            return ExportArtifact(
                file_path=export_path,
                filename=f"{job_slug}.{fmt}",
                media_type=EXPORT_MEDIA_TYPES[fmt],
                file_size_bytes=file_size,
                cached=False,
            )
