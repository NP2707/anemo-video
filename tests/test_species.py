import copy
import json
import threading
import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app
from app.species import functions as species_functions
from app.species.models import SpeciesEstimate
from app.species.schemas import WorkerResult
from tests.test_analyses import environment, running, start, finished, with_masks


def prediction():
    return {
        "model": "Qwen/Qwen3-VL-4B-Instruct",
        "model_revision": "ebb281ec70b05090aa6165b016eac8ec08e71b17",
        "raw_model_output": "synthetic output", "processing_seconds": 0.1,
        "crop_box_xyxy": [0, 0, 20, 25],
        "observation": {
            "fish_visible": True, "visible_features": ["silver body"],
            "candidate_species": [{"scientific_name": "Sparus aurata", "common_name": "Yellowtail",
                "supporting_feature": "silver body", "feature_needed_to_distinguish": "head markings"}],
            "broader_group": None, "uncertainties": ["blurred tail"],
        },
    }


class FakeEstimator:
    available = True

    def __init__(self):
        self.payload = prediction()
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.calls = 0

    def stop(self):
        pass

    def run(self, job, progress, stopped):
        self.calls += 1
        self.entered.set()
        while not self.release.wait(0.01):
            if stopped.is_set():
                raise RuntimeError("Interrupted")
        return copy.deepcopy(self.payload)


@pytest.fixture
def species_worker(environment, monkeypatch, tmp_path):
    settings, _ = environment
    settings.species_corpus_dir = tmp_path / "corpus"
    settings.species_corpus_dir.mkdir()
    (settings.species_corpus_dir / "species_name_index.json").write_text(json.dumps([
        {"scientific_name": "Sparus aurata", "common_name": "Gilthead seabream", "fishbase_id": 1164},
    ]))
    (settings.species_corpus_dir / "denmark_candidates.json").write_text(json.dumps({
        "metadata": {"version": "test"}, "records": [
            {"SpecCode": 1164, "CurrentPresence": "possible"},
        ],
    }))
    settings.analysis_model_cache = tmp_path / "cache"
    (settings.analysis_model_cache / "models--Qwen--Qwen3-VL-4B-Instruct").mkdir(parents=True)
    worker = FakeEstimator()
    monkeypatch.setattr(species_functions, "SpeciesWorker", lambda settings: worker)
    return worker


@pytest.fixture
def species_ready(species_worker, running):
    client, video_id, sam = running
    with_masks(sam)
    run_id = start(client, video_id).json()["id"]
    assert finished(client, run_id)["status"] == "completed"
    client.app.state.analyses.thread.join(1)
    endpoint = f"/api/analyses/{run_id}/proposals/s0000-p0000/species"
    return client, video_id, sam, endpoint, run_id


def estimated(client, endpoint):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        row = client.get(endpoint).json()
        if row and row["status"] in {"completed", "failed"}:
            return row
        time.sleep(0.01)
    raise AssertionError("Species job did not finish")


def test_on_click_result_is_normalized_cached_and_survives_restart(species_ready, species_worker, environment):
    client, _, _, endpoint, run_id = species_ready
    assert client.get(endpoint).json() is None
    original = client.get(f"/api/analyses/{run_id}/result").json()
    assert client.post(endpoint).status_code == 202
    row = estimated(client, endpoint)
    assert row["status"] == "completed"
    candidate = row["result"]["candidate_species"][0]
    assert candidate["common_name"] == "Gilthead seabream"
    assert candidate["model_common_name_raw"] == "Yellowtail"
    assert candidate["denmark_record"] == "possible"
    assert candidate["source_url"].endswith("/1164")
    client.app.state.species.thread.join(1)
    assert client.post(endpoint).json()["id"] == row["id"]
    assert species_worker.calls == 1
    assert client.get(f"/api/analyses/{run_id}/reviews").json() == []
    assert client.get(f"/api/analyses/{run_id}/result").json() == original
    with TestClient(create_app(environment[0])) as restarted:
        assert restarted.get(endpoint).json() == row


def test_sam_and_species_share_one_job_lock_in_both_directions(species_ready, species_worker, environment):
    client, video_id, sam, endpoint, _ = species_ready
    species_worker.release.clear()
    assert client.post(endpoint).status_code == 202
    assert species_worker.entered.wait(1)
    assert client.get("/api/analyses/status").json()["active_species"]
    assert start(client, video_id).status_code == 409
    with TestClient(create_app(environment[0])) as other:
        assert other.post(endpoint).status_code == 409
        assert other.get(endpoint).json()["status"] == "running"
    species_worker.release.set()
    assert estimated(client, endpoint)["status"] == "completed"
    client.app.state.species.thread.join(1)
    sam.release.clear()
    new_run = start(client, video_id).json()["id"]
    assert sam.entered.wait(1)
    assert client.post(endpoint).status_code == 409
    sam.release.set()
    assert finished(client, new_run)["status"] == "completed"


def test_invalid_output_fails_then_retries_without_hiding_uncertain_suggestions(species_ready, species_worker):
    client, _, _, endpoint, _ = species_ready
    species_worker.payload["observation"]["visible_features"] = ["x"] * 5
    client.post(endpoint)
    assert estimated(client, endpoint)["status"] == "failed"
    client.app.state.species.thread.join(1)
    species_worker.payload = prediction()
    species_worker.payload["observation"]["fish_visible"] = None
    client.post(endpoint)
    row = estimated(client, endpoint)
    assert row["status"] == "completed"
    assert row["result"]["fish_visible"] is None
    assert len(row["result"]["candidate_species"]) == 1


def test_unknown_name_is_unverified_and_has_no_fabricated_link(species_ready, species_worker):
    client, _, _, endpoint, _ = species_ready
    species_worker.payload["observation"]["candidate_species"][0]["scientific_name"] = "Invented animal"
    client.post(endpoint)
    candidate = estimated(client, endpoint)["result"]["candidate_species"][0]
    assert candidate["name_verified_in_corpus"] is False
    assert candidate["common_name"] is None
    assert candidate["source_url"] is None


def test_species_recovery(species_ready, environment):
    client, _, _, endpoint, run_id = species_ready
    with Session(client.app.state.engine) as session:
        session.add(SpeciesEstimate(id=uuid4(), analysis_id=run_id, proposal_id="s0000-p0000",
            status="running", created_at=datetime.now(UTC)))
        session.commit()
    with TestClient(create_app(environment[0])) as restarted:
        assert restarted.get(endpoint).json()["status"] == "failed"
        assert "interrupted" in restarted.get(endpoint).json()["error"].lower()


def test_maximum_frame_limit_cannot_be_raised_past_250():
    assert Settings(_env_file=None).max_analysis_frames == 250
    with pytest.raises(ValidationError):
        Settings(_env_file=None, max_analysis_frames=251)


def test_api_rejects_sampling_over_250_frames(running):
    client, video_id, _ = running
    with Session(client.app.state.engine) as session:
        from app.videos.models import Video
        session.get(Video, video_id).duration_seconds = 60.013
        session.commit()
    response = client.post(f"/api/videos/{video_id}/analyses", json={"sampling_fps": 4.2})
    assert response.status_code == 422
    assert "limit is 250" in response.json()["detail"]
