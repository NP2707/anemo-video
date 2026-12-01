"""Bounded, server-owned analysis image storage."""

import shutil
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException


def run_directory(settings, analysis_id: UUID) -> Path:
    return settings.analysis_artifact_dir / str(analysis_id)


def remove_run_assets(settings, analysis_id: UUID):
    shutil.rmtree(run_directory(settings, analysis_id), ignore_errors=True)


def check_asset_capacity(settings):
    root = settings.analysis_artifact_dir
    root.mkdir(parents=True, exist_ok=True)
    used = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    reservation = settings.max_analysis_artifact_mb * 1024**2
    if used + reservation > settings.max_analysis_artifact_storage_mb * 1024**2:
        raise HTTPException(507, "The analysis image storage limit has been reached.")
    if shutil.disk_usage(root).free < reservation + 512 * 1024**2:
        raise HTTPException(507, "There is not enough free disk space for analysis images.")


def asset_path(settings, analysis_id: UUID, name: str) -> Path:
    root = run_directory(settings, analysis_id).resolve()
    path = root / name
    if path.resolve().parent != root or path.is_symlink() or not path.is_file():
        raise HTTPException(404, "The saved analysis image is missing.")
    return path
