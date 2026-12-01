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
    prompt: str = Field(max_length=80)
    score: Finite = Field(ge=0, le=1)
    box_xyxy: list[Finite] = Field(min_length=4, max_length=4)


class Sample(BaseModel):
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
    samples: list[Sample] = Field(min_length=1, max_length=300)
    sampling_interval_seconds: Finite = Field(gt=0)
    processing_seconds: Finite = Field(ge=0)
