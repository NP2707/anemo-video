import json
import sys
import threading
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.analysis import functions
from app.analysis.bridge import Sam3Worker, WorkerError
from app.analysis.models import Analysis
from app.config import Settings
from app.main import create_app
from app.videos.models import Video


def result():
    return {
        "model": "facebook/sam3", "model_revision": "test-revision",
        "video": {"width": 32, "height": 32, "duration_seconds": 8.0},
        "samples": [
            {"timestamp_s": 0.0, "objects": [
                {"prompt": "fish", "score": 0.9, "box_xyxy": [1, 2, 20, 25]},
            ]},
            {"timestamp_s": 1.0, "objects": []},
        ],
        "sampling_interval_seconds": 1.0, "processing_seconds": 0.1,
    }


class FakeWorker:
    available = True

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.failure = None
        self.payload = result()

    def run(self, job, progress, stopped):
        self.entered.set()
        progress({"completed": 1, "total": job["max_frames"], "phase": "Scanning video"})
        while not self.release.wait(0.01):
            if stopped.is_set():
                raise WorkerError("Interrupted")
        if self.failure:
            raise self.failure
        return self.payload

    def stop(self):
        pass


@pytest.fixture
def environment(tmp_path, monkeypatch):
    base = Settings()
    schema = "analysis_test_" + uuid4().hex
    admin = create_engine(base.database_url)
    with admin.begin() as connection:
        connection.execute(text("CREATE SCHEMA " + schema))
    database_url = make_url(base.database_url).update_query_dict({"options": "-csearch_path=" + schema})
    settings = Settings(
        _env_file=None, database_url=database_url.render_as_string(hide_password=False),
        upload_dir=tmp_path / "uploads", analysis_log_dir=tmp_path / "logs",
    )
    worker = FakeWorker()
    monkeypatch.setattr(functions, "Sam3Worker", lambda settings: worker)
    try:
        yield settings, worker
    finally:
        with admin.begin() as connection:
            connection.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        admin.dispose()


@pytest.fixture
def running(environment):
    settings, worker = environment
    with TestClient(create_app(settings)) as client:
        video_id = uuid4()
        with Session(client.app.state.engine) as session:
            session.add(Video(
                id=video_id, filename="synthetic.mp4", size_bytes=4, content_type="video/mp4",
                width=32, height=32, duration_seconds=8, created_at=datetime.now(UTC),
            ))
            session.commit()
        (settings.upload_dir / str(video_id)).write_bytes(b"test")
        yield client, video_id, worker


def start(client, video_id):
    return client.post(f"/api/videos/{video_id}/analyses")


def finished(client, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get("/api/analyses/" + run_id)
        if response.json()["status"] in {"completed", "failed"}:
            return response.json()
        time.sleep(0.01)
    raise AssertionError("Analysis did not finish")


def test_job_returns_immediately_and_blocks_a_second_job(running):
    client, video_id, worker = running
    worker.release.clear()
    response = start(client, video_id)
    assert response.status_code == 202
    assert worker.entered.wait(1)
    run_id = response.json()["id"]
    assert client.get("/api/analyses/status").json()["active"]["id"] == run_id
    assert start(client, video_id).status_code == 409
    assert client.get(f"/api/analyses/{run_id}/result").status_code == 409
    assert client.get("/health").status_code == 200
    worker.release.set()
    assert finished(client, run_id)["status"] == "completed"


def test_second_app_cannot_admit_or_mark_a_running_job_failed(running, environment):
    client, video_id, worker = running
    settings, _ = environment
    worker.release.clear()
    run_id = start(client, video_id).json()["id"]
    assert worker.entered.wait(1)
    with TestClient(create_app(settings)) as other:
        assert start(other, video_id).status_code == 409
        assert other.get("/api/analyses/" + run_id).json()["status"] == "running"
    worker.release.set()
    assert finished(client, run_id)["status"] == "completed"


def test_saved_result_survives_app_restart(running, environment):
    client, video_id, _ = running
    settings, _ = environment
    run_id = start(client, video_id).json()["id"]
    assert finished(client, run_id)["status"] == "completed"
    with TestClient(create_app(settings)) as restarted:
        history = restarted.get(f"/api/videos/{video_id}/analyses").json()
        assert history[0]["id"] == run_id
        assert restarted.get(history[0]["result_url"]).json() == result()


def test_failure_releases_capacity_and_can_be_retried(running):
    client, video_id, worker = running
    worker.failure = WorkerError("Simulated model timeout")
    first = start(client, video_id).json()
    assert finished(client, first["id"])["error"] == "Simulated model timeout"
    # Join also checks that the database advisory lock was released.
    client.app.state.analyses.thread.join(timeout=1)
    worker.failure = None
    second = start(client, video_id)
    assert second.status_code == 202
    assert finished(client, second.json()["id"])["status"] == "completed"


def test_invalid_model_output_is_not_saved_as_success(running):
    client, video_id, worker = running
    worker.payload["samples"][0]["objects"][0]["score"] = float("nan")
    run_id = start(client, video_id).json()["id"]
    assert finished(client, run_id)["status"] == "failed"
    assert client.get(f"/api/analyses/{run_id}/result").status_code == 409


def test_abandoned_job_is_marked_failed_on_restart(running, environment):
    client, video_id, _ = running
    settings, _ = environment
    run_id = uuid4()
    with Session(client.app.state.engine) as session:
        session.add(Analysis(
            id=run_id, video_id=video_id, status="running", phase="Scanning",
            completed_frames=1, total_frames=8, parameters={}, result=None, error=None,
            created_at=datetime.now(UTC), finished_at=None,
        ))
        session.commit()
    with TestClient(create_app(settings)) as restarted:
        run = restarted.get("/api/analyses/" + str(run_id)).json()
        assert run["status"] == "failed"
        assert "interrupted" in run["error"].lower()


def test_unknown_video_and_analysis(running):
    client, _, _ = running
    assert start(client, uuid4()).status_code == 404
    assert client.get("/api/analyses/" + str(uuid4())).status_code == 404


def test_missing_runtime_and_run_storage_limit(running, environment):
    client, video_id, worker = running
    settings, _ = environment
    worker.available = False
    assert start(client, video_id).status_code == 503
    worker.available = True
    settings.max_analysis_runs = 1
    run_id = start(client, video_id).json()["id"]
    assert finished(client, run_id)["status"] == "completed"
    client.app.state.analyses.thread.join(timeout=1)
    assert start(client, video_id).status_code == 507


def test_bridge_times_out_and_kills_a_stalled_worker(tmp_path, monkeypatch):
    import subprocess

    settings = Settings(
        _env_file=None, analysis_python=sys.executable,
        analysis_timeout_seconds=0.15, analysis_log_dir=tmp_path,
    )
    worker = Sam3Worker(settings)
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
    )
    worker.process = process
    monkeypatch.setattr(worker, "_start", lambda: process)
    with pytest.raises(WorkerError, match="time limit"):
        worker.run({"id": "test"}, lambda event: None, threading.Event())
    assert process.poll() is not None


def test_worker_exits_if_its_api_parent_is_killed():
    import os
    from pathlib import Path
    import signal
    import subprocess
    from app.config import PROJECT_DIR

    code = (
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, " + repr(str(PROJECT_DIR / "app/analysis/worker.py")) + "], "
        "stdin=subprocess.PIPE, stdout=subprocess.PIPE); "
        "assert b\"ready\" in child.stdout.readline(); "
        "print(child.pid, flush=True); time.sleep(30)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True,
    )
    try:
        worker_pid = int(parent.stdout.readline())
        parent.kill()
        parent.wait(timeout=2)
        deadline = time.monotonic() + 2
        status_file = Path(f"/proc/{worker_pid}/stat")
        while status_file.exists() and time.monotonic() < deadline:
            if status_file.read_text().split()[2] == "Z":
                break
            time.sleep(0.01)
        assert not status_file.exists() or status_file.read_text().split()[2] == "Z"
    finally:
        try:
            os.killpg(parent.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        parent.wait(timeout=2)
        parent.stdout.close()
