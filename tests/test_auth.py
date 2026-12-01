import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


PASSWORD = "a-long-synthetic-test-password"


@pytest.fixture
def protected_app(tmp_path):
    return create_app(Settings(
        _env_file=None,
        upload_dir=tmp_path / "uploads",
        reviewer_username="reviewer",
        reviewer_password=PASSWORD,
    ))


@pytest.fixture
def client(protected_app):
    # These middleware/static/health checks do not need a database lifespan.
    return TestClient(protected_app, base_url="http://127.0.0.1")


@pytest.mark.parametrize("path", [
    "/", "/api/videos", "/api/videos/limits", "/docs", "/openapi.json",
    "/api/analyses/status",
    "/api/analyses/00000000-0000-0000-0000-000000000001/proposals/s0000-p0000/species",
    "/api/analyses/00000000-0000-0000-0000-000000000001/samples/0/frame",
    "/api/analyses/00000000-0000-0000-0000-000000000001/proposals/s0000-p0000/mask",
    "/api/analyses/00000000-0000-0000-0000-000000000001/result",
    "/static/app.js", "/health",
    "/api/videos/00000000-0000-0000-0000-000000000001/file",
    "/api/videos/00000000-0000-0000-0000-000000000001/playback",
])
def test_anonymous_access_is_blocked(client, path):
    response = client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("authorization", [
    "Bearer wrong", "Basic @@@", "Basic " + base64.b64encode(b"no-colon").decode(),
    "Basic " + base64.b64encode(b"reviewer:wrong-password").decode(),
])
def test_bad_credentials_are_rejected(client, authorization):
    response = client.get("/", headers={"Authorization": authorization})
    assert response.status_code == 401


def test_authenticated_page_and_assets_work(client):
    client.auth = ("reviewer", PASSWORD)
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    response = client.get("/health")
    assert response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize("headers", [
    {"Origin": "https://another-site.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_cross_site_uploads_are_rejected(client, headers):
    response = client.post("/api/videos", auth=("reviewer", PASSWORD), headers=headers)
    assert response.status_code == 403


def test_same_origin_and_api_requests_reach_upload_validation(client):
    for headers in [{}, {"Origin": "http://127.0.0.1"}]:
        response = client.post("/api/videos", auth=("reviewer", PASSWORD), headers=headers)
        assert response.status_code == 415  # The expected missing-multipart error.


def test_public_http_does_not_prompt_for_a_password(protected_app):
    client = TestClient(protected_app, base_url="http://review.example")
    response = client.get("/")
    assert response.status_code == 400
    assert "www-authenticate" not in response.headers


def test_public_https_accepts_credentials(protected_app):
    client = TestClient(protected_app, base_url="https://review.example")
    assert client.get("/health", auth=("reviewer", PASSWORD)).status_code == 200
    response = client.post(
        "/api/videos", auth=("reviewer", PASSWORD),
        headers={"Origin": "https://review.example"},
    )
    assert response.status_code == 415


def test_unauthenticated_upload_never_reads_body_or_reserves_capacity(protected_app):
    messages = []

    async def receive():
        raise AssertionError("An unauthenticated upload body must not be read.")

    async def send(message):
        messages.append(message)

    asyncio.run(protected_app({
        "type": "http", "method": "POST", "scheme": "http",
        "path": "/api/videos", "headers": [(b"host", b"127.0.0.1")],
    }, receive, send))
    assert messages[0]["status"] == 401
    assert protected_app.state.upload_limits.active == 0
    assert not protected_app.state.upload_limits.recent


def test_review_entrypoint_refuses_a_weak_password(monkeypatch):
    import importlib
    monkeypatch.setenv("REVIEWER_PASSWORD", "short")
    with pytest.raises(RuntimeError, match="strong reviewer password"):
        importlib.import_module("app.review")
