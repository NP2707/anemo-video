from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool

ShortText = Annotated[str, Field(max_length=500)]
Name = Annotated[str, Field(min_length=1, max_length=160)]


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scientific_name: Name
    common_name: ShortText
    supporting_feature: ShortText
    feature_needed_to_distinguish: ShortText


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fish_visible: StrictBool | None
    visible_features: list[ShortText] = Field(max_length=4)
    candidate_species: list[Candidate] = Field(max_length=3)
    broader_group: ShortText | None
    uncertainties: list[ShortText] = Field(max_length=8)


class WorkerResult(BaseModel):
    observation: Observation
    raw_model_output: str = Field(max_length=12000)
    processing_seconds: float = Field(ge=0, allow_inf_nan=False)
    crop_box_xyxy: list[int] = Field(min_length=4, max_length=4)
    model: Literal["Qwen/Qwen3-VL-4B-Instruct"]
    model_revision: Literal["ebb281ec70b05090aa6165b016eac8ec08e71b17"]


class EstimateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    analysis_id: UUID
    proposal_id: str
    status: Literal["running", "completed", "failed"]
    result: dict | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
