import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine

from app.analysis.functions import AnalysisManager
from app.analysis.routes import router as analyses_router
from app.auth import ReviewerAccessMiddleware
from app.species.functions import SpeciesManager
from app.species.routes import router as species_router
from app.config import Settings
from app.database import Base
from app.videos.limits import UploadAdmissionMiddleware, UploadLimits
from app.videos.routes import router as videos_router


STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
        )
        app.state.engine = engine
        try:
            # Initial prototype schema; use migrations when the schema evolves.
            Base.metadata.create_all(engine)
            app.state.analyses = AnalysisManager(engine, settings)
            app.state.analyses.recover()
            app.state.species = SpeciesManager(engine, settings, app.state.analyses)
            app.state.analyses.species = app.state.species
            app.state.species.recover()
            try:
                yield
            finally:
                await asyncio.to_thread(app.state.species.close)
                await asyncio.to_thread(app.state.analyses.close)
        finally:
            engine.dispose()

    app = FastAPI(
        title="Anemo Video",
        version="0.2.0",
        lifespan=lifespan,
        max_body_size=settings.max_upload_bytes + 64 * 1024,
        form_limits={"max_files": 1, "max_fields": 0},
    )
    app.state.settings = settings
    app.state.upload_limits = UploadLimits(settings)
    app.add_middleware(UploadAdmissionMiddleware, limits=app.state.upload_limits)
    if settings.reviewer_password:
        # Last-added middleware runs first, before upload admission/body parsing.
        app.add_middleware(
            ReviewerAccessMiddleware,
            username=settings.reviewer_username,
            password=settings.reviewer_password.get_secret_value(),
        )
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(videos_router)
    app.include_router(analyses_router)
    app.include_router(species_router)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
