"""Fail-closed entry point for the password-protected home review server."""

from app.config import PROJECT_DIR, Settings
from app.main import create_app


def review_settings() -> Settings:
    settings = Settings(
        _env_file=(PROJECT_DIR / ".env", PROJECT_DIR / ".env.review")
    )
    if not settings.reviewer_password or len(settings.reviewer_password.get_secret_value()) < 20:
        raise RuntimeError("Run scripts/review.py setup to create a strong reviewer password.")
    return settings


app = create_app(review_settings())
