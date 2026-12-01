from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_DIR / ".env", extra="ignore")

    database_url: str = (
        "postgresql+psycopg://anemo:anemo-local@127.0.0.1:5432/anemo"
    )
    upload_dir: Path = PROJECT_DIR / "data" / "uploads"
    max_upload_mb: int = Field(default=250, gt=0)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024
