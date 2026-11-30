from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
from pathlib import Path


class AssemblyError(RuntimeError):
    """Raised when ffmpeg chapter assembly fails."""


def _escape_concat_path(path: Path) -> str:
    resolved = str(path.resolve())
    return resolved.replace("'", "'\\''")


def _write_concat_list(paths: list[Path], list_file: Path) -> None:
    lines = [f"file '{_escape_concat_path(path)}'" for path in paths]
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_subprocess(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise AssemblyError(f"Command {' '.join(cmd[:3])} failed ({result.returncode}): {stderr}")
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
        raise AssemblyError(
            f"Invalid duration reported by ffprobe for {audio_path}: {raw!r}"
        ) from exc
    if duration <= 0.0:
        raise AssemblyError(f"Assembled audio {audio_path} has non-positive duration ({duration}).")
    return duration


def _assemble_chapter_sync(
    chunk_wav_paths: list[Path],
    output_flac_path: Path,
    cleanup_dir: Path | None,
) -> float:
    if not chunk_wav_paths:
        raise AssemblyError("Cannot assemble a chapter with zero chunk WAV files.")

    missing = [str(path) for path in chunk_wav_paths if not path.exists()]
    if missing:
        raise AssemblyError(f"Missing chunk WAV files for assembly: {', '.join(missing)}")

    output_flac_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".txt",
        prefix="homeros_concat_",
        delete=False,
        encoding="utf-8",
    ) as tmp:
        concat_list_path = Path(tmp.name)

    try:
        _write_concat_list(chunk_wav_paths, concat_list_path)
        _run_subprocess(
            [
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
                "flac",
                "-ar",
                "24000",
                "-ac",
                "1",
                str(output_flac_path),
            ]
        )

        if not output_flac_path.exists() or output_flac_path.stat().st_size == 0:
            raise AssemblyError(f"Assembled FLAC file is missing or empty: {output_flac_path}")

        duration_seconds = _probe_duration_seconds(output_flac_path)
    finally:
        concat_list_path.unlink(missing_ok=True)

    if cleanup_dir is not None and cleanup_dir.exists():
        shutil.rmtree(cleanup_dir, ignore_errors=True)

    return duration_seconds


async def assemble_chapter(
    *,
    chunk_wav_paths: list[Path],
    output_flac_path: Path,
    cleanup_dir: Path | None = None,
) -> float:
    return await asyncio.to_thread(
        _assemble_chapter_sync,
        chunk_wav_paths,
        output_flac_path,
        cleanup_dir,
    )
