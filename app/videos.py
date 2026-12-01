from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import av
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, computed_field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import Video, get_session


router = APIRouter(prefix="/api/videos", tags=["videos"])
DatabaseSession = Annotated[Session, Depends(get_session)]
CHUNK_SIZE = 1024 * 1024


class VideoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    size_bytes: int
    content_type: str
    width: int
    height: int
    duration_seconds: float | None
    created_at: datetime

    @computed_field
    @property
    def file_url(self) -> str:
        return f"/api/videos/{self.id}/file"


def inspect_video(path: Path) -> dict:
    """Check that the content has a decodable video frame, independent of its name."""
    try:
        # Only accept standalone media containers, not playlists or URL references.
        with av.open(
            str(path),
            options={
                "protocol_whitelist": "file",
                "format_whitelist": (
                    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,"
                    "ogg,flv,asf,h264,hevc,m4v,mjpeg"
                ),
                "enable_drefs": "0",
            },
        ) as container:
            if not container.streams.video:
                raise HTTPException(415, "The file does not contain a video stream.")
            stream = container.streams.video[0]
            frame = next(container.decode(stream), None)
            if frame is None:
                raise HTTPException(415, "The video does not contain a readable frame.")
            duration = None
            if stream.duration is not None and stream.time_base is not None:
                duration = float(stream.duration * stream.time_base)
            elif container.duration is not None:
                duration = container.duration / av.time_base

            formats = set(container.format.name.split(","))
            with path.open("rb") as source:
                header = source.read(4096)
            if "webm" in formats and b"\x42\x82\x84webm" in header:
                content_type = "video/webm"
            elif "matroska" in formats:
                # FFmpeg uses the same demuxer name for WebM and Matroska.
                content_type = "video/x-matroska"
            elif "mp4" in formats or "mov" in formats:
                content_type = (
                    "video/quicktime"
                    if container.metadata.get("major_brand", "").strip() == "qt"
                    else "video/mp4"
                )
            elif "avi" in formats:
                content_type = "video/x-msvideo"
            elif "mpegts" in formats:
                content_type = "video/mp2t"
            elif "mpeg" in formats:
                content_type = "video/mpeg"
            elif "ogg" in formats:
                content_type = "video/ogg"
            else:
                content_type = "application/octet-stream"
            return {
                "width": frame.width,
                "height": frame.height,
                "duration_seconds": duration,
                "content_type": content_type,
            }
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        raise HTTPException(415, "The file is not a readable video.") from exc


@router.post("", response_model=VideoResponse, status_code=201)
def upload_video(
    request: Request,
    session: DatabaseSession,
    file: Annotated[UploadFile, File(description="A video file, up to MAX_UPLOAD_MB.")],
) -> VideoResponse:
    settings = request.app.state.settings
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename or len(filename) > 255 or any(ord(char) < 32 for char in filename):
        raise HTTPException(400, "Provide a filename of at most 255 characters.")
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(413, f"Video exceeds the {settings.max_upload_mb} MiB limit.")

    video_id = uuid4()
    destination = settings.upload_dir / str(video_id)
    temporary = settings.upload_dir / f"{video_id}.part"
    try:
        size = 0
        with temporary.open("xb") as output:
            while chunk := file.file.read(CHUNK_SIZE):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(413, f"Video exceeds the {settings.max_upload_mb} MiB limit.")
                output.write(chunk)
        if size == 0:
            raise HTTPException(400, "The uploaded file is empty.")

        metadata = inspect_video(temporary)
        video = Video(
            id=video_id,
            filename=filename,
            size_bytes=size,
            created_at=datetime.now(UTC),
            **metadata,
        )
        result = VideoResponse.model_validate(video)
        temporary.replace(destination)
        session.add(video)
        session.commit()
        return result
    except Exception as exc:
        session.rollback()
        temporary.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        if isinstance(exc, SQLAlchemyError):
            raise HTTPException(503, "Unable to save video metadata. Please retry.") from exc
        if isinstance(exc, OSError):
            raise HTTPException(507, "Unable to store the uploaded video.") from exc
        raise
    finally:
        file.file.close()


@router.get("", response_model=list[VideoResponse])
def list_videos(
    session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Video]:
    return list(
        session.scalars(
            select(Video)
            .order_by(Video.created_at.desc(), Video.id)
            .offset(offset)
            .limit(limit)
        )
    )


@router.get("/{video_id}", response_model=VideoResponse)
def get_video(video_id: UUID, session: DatabaseSession) -> Video:
    video = session.get(Video, video_id)
    if video is None:
        raise HTTPException(404, "Video not found.")
    return video


@router.get("/{video_id}/file", response_class=FileResponse)
def get_video_file(
    video_id: UUID, request: Request, session: DatabaseSession
) -> FileResponse:
    video = get_video(video_id, session)
    path = request.app.state.settings.upload_dir / str(video.id)
    if not path.is_file():
        raise HTTPException(404, "The stored video file is missing.")
    return FileResponse(
        path,
        media_type=video.content_type,
        filename=video.filename,
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )
