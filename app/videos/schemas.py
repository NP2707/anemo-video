from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field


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

    @computed_field
    @property
    def playback_url(self) -> str:
        return f"/api/videos/{self.id}/playback"
