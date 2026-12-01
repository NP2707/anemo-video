from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.analysis.assets import asset_path
from app.analysis.routes import DatabaseSession, completed_result, find_proposal
from app.species.models import SpeciesEstimate
from app.species.schemas import EstimateResponse

router = APIRouter(tags=["experimental species"])


def selected_fish(session, analysis_id, proposal_id):
    result = completed_result(session, analysis_id)
    proposal = find_proposal(result, proposal_id)
    if proposal.prompt != "fish":
        raise HTTPException(422, "Experimental species estimates currently support fish proposals.")
    sample = next(sample for sample in result.samples if any(p.proposal_id == proposal_id for p in sample.objects))
    return sample, proposal


@router.get("/api/analyses/{analysis_id}/proposals/{proposal_id}/species", response_model=EstimateResponse | None)
def get_estimate(analysis_id: UUID, proposal_id: str, session: DatabaseSession):
    selected_fish(session, analysis_id, proposal_id)
    return session.scalar(select(SpeciesEstimate).where(
        SpeciesEstimate.analysis_id == analysis_id, SpeciesEstimate.proposal_id == proposal_id,
    ))


@router.post("/api/analyses/{analysis_id}/proposals/{proposal_id}/species", response_model=EstimateResponse, status_code=202)
def start_estimate(analysis_id: UUID, proposal_id: str, request: Request, session: DatabaseSession):
    sample, proposal = selected_fish(session, analysis_id, proposal_id)
    frame = asset_path(request.app.state.settings, analysis_id, sample.frame_image)
    return request.app.state.species.submit(analysis_id, proposal_id, frame, proposal.box_xyxy)
