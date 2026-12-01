import logging
import threading
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.analysis.bridge import Sam3Worker, WorkerError
from app.config import PROJECT_DIR
from app.species.catalog import SpeciesCatalog
from app.species.models import SpeciesEstimate
from app.species.schemas import EstimateResponse

logger = logging.getLogger(__name__)


class SpeciesWorker(Sam3Worker):
    worker_script = PROJECT_DIR / "app/species/worker.py"
    model_label = "Species estimator"
    log_name = "species-worker.log"

    @property
    def timeout_seconds(self):
        return self.settings.species_timeout_seconds


class SpeciesManager:
    def __init__(self, engine, settings, analyses):
        self.engine, self.settings, self.analyses = engine, settings, analyses
        self.worker = SpeciesWorker(settings)
        self.stopped = threading.Event()
        self.thread = None
        self.catalog = None

    @property
    def available(self):
        return self.worker.available and all(
            (self.settings.species_corpus_dir / name).is_file()
            for name in ["species_name_index.json", "denmark_candidates.json"]
        ) and (self.settings.analysis_model_cache / "models--Qwen--Qwen3-VL-4B-Instruct").is_dir()

    def active(self):
        with Session(self.engine) as session:
            row = session.scalar(select(SpeciesEstimate).where(SpeciesEstimate.status == "running"))
            return EstimateResponse.model_validate(row).model_dump(exclude={"result"}) if row else None

    def recover(self):
        connection = self.analyses._claim()
        if connection is None:
            return
        try:
            connection.execute(update(SpeciesEstimate).where(SpeciesEstimate.status == "running").values(
                status="failed", error="Estimate interrupted by a server restart. Please retry.",
                finished_at=datetime.now(UTC),
            ))
            connection.commit()
        finally:
            self.analyses._release(connection)

    def submit(self, analysis_id, proposal_id, frame_path, box):
        if self.stopped.is_set() or not self.available:
            raise HTTPException(503, "The experimental species model is not configured.")
        connection = self.analyses._claim()
        if connection is None:
            raise HTTPException(409, "Another model job is running. Please wait for it to finish.")
        estimate_id = None
        try:
            if self.catalog is None:
                self.catalog = SpeciesCatalog(self.settings.species_corpus_dir)
            with Session(self.engine, expire_on_commit=False) as session:
                row = session.scalar(select(SpeciesEstimate).where(
                    SpeciesEstimate.analysis_id == analysis_id, SpeciesEstimate.proposal_id == proposal_id,
                ))
                if row and row.status == "completed":
                    return EstimateResponse.model_validate(row)
                if row is None:
                    if session.scalar(select(func.count()).select_from(SpeciesEstimate)) >= self.settings.max_species_estimates:
                        raise HTTPException(507, "The saved species estimate limit has been reached.")
                    row = SpeciesEstimate(
                        id=uuid4(), analysis_id=analysis_id, proposal_id=proposal_id,
                        created_at=datetime.now(UTC), status="running",
                    )
                    session.add(row)
                row.status, row.error, row.result, row.finished_at = "running", None, None, None
                session.commit()
                estimate_id = row.id
                response = EstimateResponse.model_validate(row)
            # Both managers hold the same database lock while running.
            # Unload SAM before allocating Qwen weights on the shared GPU.
            self.analyses.worker.stop()
            job = {"id": str(estimate_id), "frame_path": str(frame_path.resolve()),
                   "box_xyxy": box, "max_pixels": self.settings.max_video_pixels}
            self.thread = threading.Thread(target=self._run, args=(estimate_id, job, connection), daemon=True)
            self.thread.start()
            connection = None
            return response
        except Exception:
            if estimate_id:
                with Session(self.engine) as session:
                    session.execute(update(SpeciesEstimate).where(SpeciesEstimate.id == estimate_id).values(
                        status="failed", error="Could not start the species estimate. Please retry.",
                        finished_at=datetime.now(UTC),
                    ))
                    session.commit()
            raise
        finally:
            if connection is not None:
                self.analyses._release(connection)

    def _run(self, estimate_id, job, connection):
        try:
            raw = self.worker.run(job, lambda event: None, self.stopped)
            result = self.catalog.normalize(raw)
            with Session(self.engine) as session:
                session.execute(update(SpeciesEstimate).where(SpeciesEstimate.id == estimate_id).values(
                    status="completed", result=result, finished_at=datetime.now(UTC),
                ))
                session.commit()
        except Exception as exc:
            logger.exception("Species estimate %s failed", estimate_id)
            self.worker.stop()
            error = str(exc) if isinstance(exc, WorkerError) else "The model returned an invalid or incomplete estimate. Please retry."
            with Session(self.engine) as session:
                session.execute(update(SpeciesEstimate).where(SpeciesEstimate.id == estimate_id).values(
                    status="failed", error=error[:250], finished_at=datetime.now(UTC),
                ))
                session.commit()
        finally:
            self.analyses._release(connection)

    def close(self):
        self.stopped.set()
        self.worker.stop()
        if self.thread is not None:
            self.thread.join(timeout=15)
