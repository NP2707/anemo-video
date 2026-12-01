from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.videos.limits import UploadLimits
from app.videos.media import create_preview, inspect_video
from app.videos.models import Video
from app.videos.schemas import VideoResponse


CHUNK_SIZE = 1024 * 1024


def save_video(file: UploadFile, session: Session, settings: Settings) -> VideoResponse:
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename or len(filename) > 255 or any(ord(char) < 32 for char in filename):
        raise HTTPException(400, "Provide a filename of at most 255 characters.")
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(413, f"Video exceeds the {settings.max_upload_mb} MiB limit.")

    video_id = uuid4()
    destination = settings.upload_dir / str(video_id)
    temporary = settings.upload_dir / f"{video_id}.part"
    preview = settings.upload_dir / f"{video_id}.mp4"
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

        metadata = inspect_video(temporary, settings)
        create_preview(temporary, preview, settings)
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
        preview.unlink(missing_ok=True)
        if isinstance(exc, SQLAlchemyError):
            raise HTTPException(503, "Unable to save video metadata. Please retry.") from exc
        if isinstance(exc, OSError):
            raise HTTPException(507, "Unable to store the uploaded video.") from exc
        raise
    finally:
        file.file.close()


def list_videos(session: Session, limit: int, offset: int) -> list[Video]:
    return list(
        session.scalars(
            select(Video)
            .order_by(Video.created_at.desc(), Video.id)
            .offset(offset)
            .limit(limit)
        )
    )


def get_video(video_id: UUID, session: Session) -> Video:
    video = session.get(Video, video_id)
    if video is None:
        raise HTTPException(404, "Video not found.")
    return video


def get_video_path(video: Video, settings: Settings) -> Path:
    path = settings.upload_dir / str(video.id)
    if not path.is_file():
        raise HTTPException(404, "The stored video file is missing.")
    return path


def get_playback_path(video: Video, settings: Settings, limits: UploadLimits) -> Path:
    original = get_video_path(video, settings)
    preview = settings.upload_dir / f"{video.id}.mp4"
    if not preview.is_file():
        with limits.reserve(key=str(video.id)):
            if not preview.is_file():
                create_preview(original, preview, settings)
    return preview
