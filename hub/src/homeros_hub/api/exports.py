from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse

from homeros_hub.export.transcoder import (
    TranscodeError,
    Transcoder,
    UnsupportedExportFormatError,
)
from homeros_hub.orchestration.dispatcher import JobNotFoundError, JobStateConflictError

router = APIRouter(prefix="/api/v1", tags=["exports"])


@router.get("/jobs/{job_id}/export")
async def export_job(
    job_id: str,
    request: Request,
    export_format: str = Query(default="mp3", alias="format"),
) -> FileResponse:
    transcoder: Transcoder = request.app.state.transcoder
    try:
        artifact = await transcoder.get_or_create_export(
            job_id=job_id,
            export_format=export_format,
        )
    except UnsupportedExportFormatError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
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
    except TranscodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to build export: {exc}",
        ) from exc

    return FileResponse(
        path=artifact.file_path,
        media_type=artifact.media_type,
        filename=artifact.filename,
        content_disposition_type="attachment",
    )
