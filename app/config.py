from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_DIR / ".env", extra="ignore")

    reviewer_username: str = Field(default="reviewer", min_length=1, max_length=100)
    reviewer_password: SecretStr | None = None

    database_url: str = (
        "postgresql+psycopg://anemo:anemo-local@127.0.0.1:5432/anemo"
    )
    upload_dir: Path = PROJECT_DIR / "data" / "uploads"
    max_upload_mb: int = Field(default=250, gt=0)

    max_storage_mb: int = Field(default=10240, gt=0)
    max_preview_mb: int = Field(default=500, gt=0)
    max_concurrent_uploads: int = Field(default=2, ge=1, le=4)
    max_uploads_per_minute: int = Field(default=20, gt=0)
    max_video_duration_seconds: int = Field(default=1800, gt=0)
    max_video_pixels: int = Field(default=16777216, gt=0)
    preview_timeout_seconds: int = Field(default=180, gt=0)

    analysis_python: Path = PROJECT_DIR / "inference" / ".venv" / "bin" / "python"
    analysis_model_cache: Path = PROJECT_DIR / "data" / "model-cache"
    analysis_log_dir: Path = PROJECT_DIR / "data" / "analysis-logs"
    analysis_sample_frames: int = Field(default=8, ge=1, le=250)
    analysis_timeout_seconds: float = Field(default=300, gt=0)
    max_analysis_frames: int = Field(default=250, ge=1, le=250)
    analysis_measured_fps: float = Field(default=5.56, gt=0)
    analysis_artifact_dir: Path = PROJECT_DIR / "data" / "analysis-artifacts"
    max_analysis_artifact_mb: int = Field(default=256, gt=0)
    max_analysis_artifact_storage_mb: int = Field(default=2048, gt=0)
    max_analysis_runs: int = Field(default=100, gt=0)
    species_timeout_seconds: float = Field(default=90, gt=0)
    species_corpus_dir: Path = PROJECT_DIR / "data/species"
    max_species_estimates: int = Field(default=1000, gt=0)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024
