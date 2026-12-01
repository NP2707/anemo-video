from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_session
from app.videos import functions
from app.videos.models import Video
from app.videos.schemas import VideoResponse


router = APIRouter(prefix="/api/videos", tags=["videos"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.post("", response_model=VideoResponse, status_code=201)
def upload_video(
    request: Request,
    session: DatabaseSession,
    file: Annotated[UploadFile, File(description="A video file, up to MAX_UPLOAD_MB.")],
) -> VideoResponse:
    return functions.save_video(file, session, request.app.state.settings)


@router.get("", response_model=list[VideoResponse])
def list_videos(
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Video]:
    return functions.list_videos(session, limit, offset)


@router.get("/limits")
def upload_limits(request: Request) -> dict[str, int]:
    settings = request.app.state.settings
    return {
        "max_file_bytes": settings.max_upload_bytes,
        "max_batch_files": 20,
        "max_batch_bytes": 1024**3,
        "parallel_uploads": settings.max_concurrent_uploads,
        "max_duration_seconds": settings.max_video_duration_seconds,
    }


@router.get("/{video_id}", response_model=VideoResponse)
def get_video(video_id: UUID, session: DatabaseSession) -> Video:
    return functions.get_video(video_id, session)


@router.get("/{video_id}/file", response_class=FileResponse)
def get_video_file(
    video_id: UUID, request: Request, session: DatabaseSession
) -> FileResponse:
    video = functions.get_video(video_id, session)
    path = functions.get_video_path(video, request.app.state.settings)
    return FileResponse(
        path,
        media_type=video.content_type,
        filename=video.filename,
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{video_id}/playback", response_class=FileResponse)
def get_playback(video_id: UUID, request: Request, session: DatabaseSession) -> FileResponse:
    video = functions.get_video(video_id, session)
    path = functions.get_playback_path(video, request.app.state.settings, request.app.state.upload_limits)
    return FileResponse(path, media_type="video/mp4", headers={"X-Content-Type-Options": "nosniff"})
