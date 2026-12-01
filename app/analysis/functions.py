import json
import logging
import math
import threading
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.analysis.assets import asset_path, check_asset_capacity, remove_run_assets, run_directory
from app.analysis.bridge import Sam3Worker, WorkerError
from app.analysis.models import Analysis
from app.analysis.schemas import AnalysisResponse, ScanResult
from app.config import Settings
from app.videos.models import Video

logger = logging.getLogger(__name__)
# Session-level advisory lock is shared by all app processes using this schema.
LOCK = "hashtext(current_schema()), 746031"
ACTIVE = ("starting", "running")


def get_analysis(session: Session, analysis_id: UUID) -> Analysis:
    analysis = session.get(Analysis, analysis_id)
    if analysis is None:
        raise HTTPException(404, "Analysis not found.")
    return analysis


class AnalysisManager:
    def __init__(self, engine, settings: Settings):
        self.engine = engine
        self.settings = settings
        self.worker = Sam3Worker(settings)
        self.stopped = threading.Event()
        self.thread = None
        self.species = None

    def _claim(self):
        connection = self.engine.connect()
        try:
            claimed = connection.scalar(text(f"SELECT pg_try_advisory_lock({LOCK})"))
            connection.commit()
            if claimed:
                return connection
        except Exception:
            connection.close()
            raise
        connection.close()
        return None

    @staticmethod
    def _release(connection):
        try:
            connection.execute(text(f"SELECT pg_advisory_unlock({LOCK})"))
            connection.commit()
        finally:
            connection.close()

    def recover(self):
        # If another process still owns an analysis, leave it untouched.
        connection = self._claim()
        if connection is None:
            return
        try:
            interrupted = list(connection.scalars(select(Analysis.id).where(Analysis.status.in_(ACTIVE))))
            connection.execute(
                update(Analysis).where(Analysis.status.in_(ACTIVE)).values(
                    status="failed", phase="Interrupted", finished_at=datetime.now(UTC),
                    error="Analysis was interrupted by a server restart. Please retry.",
                )
            )
            connection.commit()
            for analysis_id in interrupted:
                remove_run_assets(self.settings, analysis_id)
        finally:
            self._release(connection)

    def state(self):
        with Session(self.engine) as session:
            active = session.scalar(
                select(Analysis).where(Analysis.status.in_(ACTIVE))
                .order_by(Analysis.created_at.desc()).limit(1)
            )
            return {
                "available": self.worker.available,
                "active": AnalysisResponse.model_validate(active) if active else None,
                "active_species": self.species.active() if self.species else None,
                "species_available": self.species.available if self.species else False,
                "sample_frames": self.settings.analysis_sample_frames,
                "max_sampling_fps": 10,
                "max_frames": self.settings.max_analysis_frames,
                "measured_inference_fps": self.settings.analysis_measured_fps,
                "prompts": ["fish", "octopus"],
                "timeout_seconds": self.settings.analysis_timeout_seconds,
            }

    def submit(self, video: Video, sampling_fps: float | None = None) -> AnalysisResponse:
        if self.stopped.is_set() or not self.worker.available:
            raise HTTPException(503, "SAM 3 is not configured on this server yet.")
        duration = video.duration_seconds
        if duration is None or not math.isfinite(duration) or duration <= 0:
            raise HTTPException(422, "This video needs a readable duration before it can be analysed.")
        count = math.ceil(duration * sampling_fps - 1e-9) if sampling_fps is not None else self.settings.analysis_sample_frames
        if not 1 <= count <= self.settings.max_analysis_frames:
            raise HTTPException(422, f"This scan needs {count} frames; the limit is {self.settings.max_analysis_frames}. Reduce frames per second.")
        source = self.settings.upload_dir / str(video.id)
        if not source.is_file():
            raise HTTPException(404, "The stored video file is missing.")
        connection = self._claim()
        if connection is None:
            raise HTTPException(409, "Another analysis is running. Please wait for it to finish.")
        analysis_id = uuid4()
        try:
            check_asset_capacity(self.settings)
            if self.species:
                self.species.worker.stop()
            with Session(self.engine, expire_on_commit=False) as session:
                if session.scalar(select(func.count()).select_from(Analysis)) >= self.settings.max_analysis_runs:
                    raise HTTPException(507, "The saved analysis limit has been reached. Contact the app owner.")
                parameters = {
                    "prompts": ["fish", "octopus"],
                    "start_seconds": 0.0, "end_seconds": duration,
                    "max_frames": count, "sampling_fps": sampling_fps,
                    "estimated_inference_seconds": round(count / self.settings.analysis_measured_fps, 1),
                }
                analysis = Analysis(
                    id=analysis_id, video_id=video.id, status="starting",
                    phase="Starting SAM 3", completed_frames=0,
                    total_frames=count,
                    parameters=parameters, result=None, error=None,
                    created_at=datetime.now(UTC), finished_at=None,
                )
                session.add(analysis)
                session.commit()
                response = AnalysisResponse.model_validate(analysis)
            job = {
                "id": str(analysis_id), "video_path": str(source.resolve()),
                **parameters, "max_pixels": self.settings.max_video_pixels,
                "artifact_dir": str(run_directory(self.settings, analysis_id).resolve()),
                "max_artifact_bytes": self.settings.max_analysis_artifact_mb * 1024**2,
            }
            self.thread = threading.Thread(
                target=self._run, args=(analysis_id, job, connection), daemon=True,
                name="sam3-analysis",
            )
            self.thread.start()
            return response
        except Exception:
            self._release(connection)
            # If thread creation failed after commit, do not leave a phantom job.
            with Session(self.engine) as session:
                analysis = session.get(Analysis, analysis_id)
                if analysis:
                    analysis.status = "failed"
                    analysis.phase = "Failed"
                    analysis.error = "Unable to start analysis. Please retry."
                    analysis.finished_at = datetime.now(UTC)
                    session.commit()
            raise

    def _run(self, analysis_id, job, connection):
        def progress(event):
            completed = int(event.get("completed", 0))
            total = int(event.get("total", job["max_frames"]))
            if not 0 <= completed <= total <= job["max_frames"]:
                raise WorkerError("SAM 3 returned invalid progress.")
            phase = str(event.get("phase", "Scanning video"))[:80]
            with Session(self.engine) as session:
                session.execute(update(Analysis).where(Analysis.id == analysis_id).values(
                    status="running", phase=phase, completed_frames=completed, total_frames=total,
                ))
                session.commit()

        try:
            raw = self.worker.run(job, progress, self.stopped)
            if len(json.dumps(raw)) > 8 * 1024**2:
                raise WorkerError("SAM 3 returned too much result data.")
            result = ScanResult.model_validate(raw)
            if len(result.samples) > job["max_frames"]:
                raise WorkerError("SAM 3 exceeded the sample limit.")
            timestamps = [sample.timestamp_s for sample in result.samples]
            if timestamps != sorted(timestamps) or any(t >= job["end_seconds"] for t in timestamps):
                raise WorkerError("SAM 3 returned invalid sample timestamps.")
            if result.artifacts_version == 1:
                expected = set()
                for sample_index, sample in enumerate(result.samples):
                    if sample.frame_image != f"frame-{sample_index:04d}.jpg":
                        raise WorkerError("SAM 3 returned invalid frame images.")
                    expected.add(sample.frame_image)
                    for object_index, proposal in enumerate(sample.objects):
                        proposal_id = f"s{sample_index:04d}-p{object_index:04d}"
                        if proposal.proposal_id != proposal_id or proposal.mask_image != proposal_id + ".png":
                            raise WorkerError("SAM 3 returned invalid segmentation images.")
                        expected.add(proposal.mask_image)
                for name in expected:
                    asset_path(self.settings, analysis_id, name)
                files = list(run_directory(self.settings, analysis_id).iterdir())
                if {p.name for p in files} != expected or sum(p.stat().st_size for p in files) > job["max_artifact_bytes"]:
                    raise WorkerError("SAM 3 exceeded the image storage limit.")
            with Session(self.engine) as session:
                session.execute(update(Analysis).where(Analysis.id == analysis_id).values(
                    status="completed", phase="Completed", completed_frames=len(result.samples),
                    total_frames=len(result.samples), result=result.model_dump(exclude_none=True),
                    finished_at=datetime.now(UTC), error=None,
                ))
                session.commit()
        except Exception as exc:
            logger.exception("Analysis %s failed", analysis_id)
            self.worker.stop()
            remove_run_assets(self.settings, analysis_id)
            error = str(exc) if isinstance(exc, WorkerError) else "SAM 3 could not finish this analysis. Please retry."
            if self.stopped.is_set():
                error = "Analysis was interrupted by a server restart. Please retry."
            try:
                with Session(self.engine) as session:
                    session.execute(update(Analysis).where(Analysis.id == analysis_id).values(
                        status="failed", phase="Failed", error=error[:250], finished_at=datetime.now(UTC),
                    ))
                    session.commit()
            except Exception:
                logger.exception("Could not save failure for analysis %s", analysis_id)
        finally:
            self._release(connection)

    def close(self):
        self.stopped.set()
        self.worker.stop()
        if self.thread is not None:
            self.thread.join(timeout=15)
