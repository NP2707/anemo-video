from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer

from app.analysis.assets import asset_path
from app.analysis.functions import get_analysis
from app.analysis.models import Analysis, ProposalReview
from app.analysis.schemas import AnalysisRequest, AnalysisResponse, ReviewRequest, ReviewResponse, ScanResult
from app.database import get_session
from app.videos.functions import get_video

router = APIRouter(tags=["analyses"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.get("/api/analyses/status")
def analysis_status(request: Request):
    return request.app.state.analyses.state()


@router.post("/api/videos/{video_id}/analyses", response_model=AnalysisResponse, status_code=202)
def start_analysis(video_id: UUID, request: Request, session: DatabaseSession, body: AnalysisRequest | None = None):
    video = get_video(video_id, session)
    return request.app.state.analyses.submit(video, body.sampling_fps if body else None)


@router.get("/api/videos/{video_id}/analyses", response_model=list[AnalysisResponse])
def list_analyses(
    video_id: UUID, session: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
):
    get_video(video_id, session)
    return list(session.scalars(
        select(Analysis).options(defer(Analysis.result)).where(Analysis.video_id == video_id)
        .order_by(Analysis.created_at.desc()).limit(limit)
    ))


@router.get("/api/analyses/{analysis_id}", response_model=AnalysisResponse)
def analysis_detail(analysis_id: UUID, session: DatabaseSession):
    return get_analysis(session, analysis_id)


@router.get("/api/analyses/{analysis_id}/result", response_model=ScanResult, response_model_exclude_none=True)
def analysis_result(analysis_id: UUID, session: DatabaseSession):
    analysis = get_analysis(session, analysis_id)
    if analysis.status != "completed" or analysis.result is None:
        raise HTTPException(409, "This analysis has no completed result yet.")
    return analysis.result


def completed_result(session, analysis_id):
    analysis = get_analysis(session, analysis_id)
    if analysis.status != "completed" or not analysis.result:
        raise HTTPException(409, "This analysis has no completed result yet.")
    result = ScanResult.model_validate(analysis.result)
    if result.artifacts_version != 1:
        raise HTTPException(409, "This older run has no saved masks. Run SAM 3 again to review segmentations.")
    return result


@router.get("/api/analyses/{analysis_id}/samples/{sample_index}/frame")
def sampled_frame(
    analysis_id: UUID, sample_index: int, request: Request, session: DatabaseSession,
):
    result = completed_result(session, analysis_id)
    if not 0 <= sample_index < len(result.samples):
        raise HTTPException(404, "Sample not found.")
    name = result.samples[sample_index].frame_image
    if not name:
        raise HTTPException(404, "The saved frame is missing.")
    return FileResponse(asset_path(request.app.state.settings, analysis_id, name), media_type="image/jpeg")


@router.get("/api/analyses/{analysis_id}/proposals/{proposal_id}/mask")
def segmentation_mask(
    analysis_id: UUID, proposal_id: str, request: Request, session: DatabaseSession,
):
    proposal = find_proposal(completed_result(session, analysis_id), proposal_id)
    return FileResponse(
        asset_path(request.app.state.settings, analysis_id, proposal.mask_image),
        media_type="image/png",
    )


def find_proposal(result, proposal_id):
    for sample in result.samples:
        for proposal in sample.objects:
            if proposal.proposal_id == proposal_id and proposal.mask_image:
                return proposal
    raise HTTPException(404, "Proposal not found in this analysis.")


@router.get("/api/analyses/{analysis_id}/reviews", response_model=list[ReviewResponse])
def list_reviews(analysis_id: UUID, session: DatabaseSession):
    get_analysis(session, analysis_id)
    return list(session.scalars(select(ProposalReview).where(ProposalReview.analysis_id == analysis_id)))


@router.put("/api/analyses/{analysis_id}/reviews/{proposal_id}", response_model=ReviewResponse)
def review_proposal(
    analysis_id: UUID, proposal_id: str, body: ReviewRequest,
    request: Request, session: DatabaseSession,
):
    proposal = find_proposal(completed_result(session, analysis_id), proposal_id)
    asset_path(request.app.state.settings, analysis_id, proposal.mask_image)
    statement = insert(ProposalReview).values(
        analysis_id=analysis_id, proposal_id=proposal_id,
        decision=body.decision, updated_at=datetime.now(UTC),
    )
    statement = statement.on_conflict_do_update(
        index_elements=[ProposalReview.analysis_id, ProposalReview.proposal_id],
        set_={"decision": statement.excluded.decision, "updated_at": statement.excluded.updated_at},
    ).returning(ProposalReview)
    review = session.scalar(statement)
    response = ReviewResponse.model_validate(review)
    session.commit()
    return response
