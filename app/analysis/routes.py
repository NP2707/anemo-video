from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.analysis.functions import get_analysis
from app.analysis.models import Analysis
from app.analysis.schemas import AnalysisResponse, ScanResult
from app.database import get_session
from app.videos.functions import get_video

router = APIRouter(tags=["analyses"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.get("/api/analyses/status")
def analysis_status(request: Request):
    return request.app.state.analyses.state()


@router.post("/api/videos/{video_id}/analyses", response_model=AnalysisResponse, status_code=202)
def start_analysis(video_id: UUID, request: Request, session: DatabaseSession):
    video = get_video(video_id, session)
    return request.app.state.analyses.submit(video)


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


@router.get("/api/analyses/{analysis_id}/result", response_model=ScanResult)
def analysis_result(analysis_id: UUID, session: DatabaseSession):
    analysis = get_analysis(session, analysis_id)
    if analysis.status != "completed" or analysis.result is None:
        raise HTTPException(409, "This analysis has no completed result yet.")
    return analysis.result
