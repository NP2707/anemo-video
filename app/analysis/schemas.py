from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field


class AnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    video_id: UUID
    status: str
    phase: str
    completed_frames: int
    total_frames: int
    parameters: dict
    error: str | None
    created_at: datetime
    finished_at: datetime | None

    @computed_field
    @property
    def result_url(self) -> str | None:
        return f"/api/analyses/{self.id}/result" if self.status == "completed" else None


Finite = Annotated[float, Field(allow_inf_nan=False)]


class Detection(BaseModel):
    proposal_id: str | None = Field(default=None, pattern=r"^s[0-9]{4}-p[0-9]{4}$")
    mask_image: str | None = Field(default=None, pattern=r"^s[0-9]{4}-p[0-9]{4}\.png$")

    mask_area_pixels: int | None = Field(default=None, ge=0)
    prompt: str = Field(max_length=80)
    score: Finite = Field(ge=0, le=1)
    box_xyxy: list[Finite] = Field(min_length=4, max_length=4)


class Sample(BaseModel):
    frame_image: str | None = Field(default=None, pattern=r"^frame-[0-9]{4}\.jpg$")

    timestamp_s: Finite = Field(ge=0)
    objects: list[Detection] = Field(max_length=400)


class VideoInfo(BaseModel):
    width: int = Field(gt=0, le=32768)
    height: int = Field(gt=0, le=32768)
    duration_seconds: Finite = Field(gt=0)


class ScanResult(BaseModel):
    model: Literal["facebook/sam3"]
    model_revision: str = Field(max_length=100)
    video: VideoInfo
    # Preserve readability of runs saved before the 250-frame admission cap.
    samples: list[Sample] = Field(min_length=1, max_length=1000)
    artifacts_version: Literal[0, 1] = 0
    sampling_interval_seconds: Finite = Field(gt=0)
    processing_seconds: Finite = Field(ge=0)


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sampling_fps: Finite | None = Field(default=None, gt=0, le=10)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["unreviewed", "accepted", "rejected"]


class ReviewResponse(ReviewRequest):
    model_config = ConfigDict(from_attributes=True)
    proposal_id: str
    updated_at: datetime
