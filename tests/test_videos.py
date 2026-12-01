import io
from uuid import UUID, uuid4

import av
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app
from app.database import Base, get_session
from app.videos.models import Video


@pytest.fixture
def settings(tmp_path):
    return Settings(upload_dir=tmp_path / "uploads", max_upload_mb=1)


@pytest.fixture
def app_factory(settings):
    # Route commits release savepoints inside this test-owned transaction.
    # Rollback removes only the records created by the test.
    engine = create_engine(settings.database_url, isolation_level="REPEATABLE READ")
    Base.metadata.create_all(engine)
    with engine.connect() as connection:
        transaction = connection.begin()

        def make_app():
            app = create_app(settings)

            def session_override():
                with Session(
                    connection,
                    expire_on_commit=False,
                    join_transaction_mode="create_savepoint",
                ) as session:
                    yield session

            app.dependency_overrides[get_session] = session_override
            return app

        try:
            yield make_app
        finally:
            transaction.rollback()
    engine.dispose()


@pytest.fixture
def client(app_factory):
    with TestClient(app_factory()) as client:
        client.baseline = client.get("/api/videos").json()
        yield client


def make_video(container_format="mp4"):
    output = io.BytesIO()
    with av.open(output, mode="w", format=container_format) as container:
        stream = container.add_stream("mpeg4", rate=24)
        stream.width = stream.height = 32
        stream.pix_fmt = "yuv420p"
        for _ in range(3):
            frame = av.VideoFrame(32, 32, "yuv420p")
            for index, plane in enumerate(frame.planes):
                plane.update(bytes([16 if index == 0 else 128]) * plane.buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output.getvalue()


@pytest.fixture(scope="session")
def video_bytes():
    return make_video()


def upload(client, payload, filename="fish.mp4"):
    return client.post(
        "/api/videos",
        files={"file": (filename, payload, "application/octet-stream")},
    )


def test_upload_metadata_download_and_range(client, video_bytes):
    response = upload(client, video_bytes)
    assert response.status_code == 201, response.text
    video = response.json()
    assert video["filename"] == "fish.mp4"
    assert video["size_bytes"] == len(video_bytes)
    assert video["width"] == video["height"] == 32
    assert video["duration_seconds"] > 0
    assert video["content_type"] == "video/mp4"
    assert video in client.get("/api/videos").json()
    assert client.get("/api/videos/" + video["id"]).json() == video
    assert client.get(video["file_url"]).content == video_bytes
    partial = client.get(video["file_url"], headers={"Range": "bytes=0-15"})
    assert partial.status_code == 206
    assert partial.content == video_bytes[:16]


def test_committed_upload_survives_app_restart(settings, video_bytes):
    video = None
    try:
        with TestClient(create_app(settings)) as first:
            response = upload(first, video_bytes)
            assert response.status_code == 201
            video = response.json()
        with TestClient(create_app(settings)) as restarted:
            assert restarted.get("/api/videos/" + video["id"]).json() == video
            assert restarted.get(video["file_url"]).content == video_bytes
    finally:
        if video is not None:
            engine = create_engine(settings.database_url)
            with engine.begin() as connection:
                connection.execute(
                    Video.__table__.delete().where(Video.id == UUID(video["id"]))
                )
            engine.dispose()


def test_duplicate_and_path_filenames_are_isolated(client, settings, video_bytes):
    first = upload(client, video_bytes, "../../fish.mp4").json()
    second = upload(client, video_bytes, "C:\\camera\\fish.mp4").json()
    assert first["filename"] == second["filename"] == "fish.mp4"
    assert first["id"] != second["id"]
    assert {path.name for path in settings.upload_dir.iterdir()} == {
        first["id"], second["id"]
    }
    assert client.get(first["file_url"]).content == video_bytes


@pytest.mark.parametrize("payload,status", [(b"", 400), (b"not a video", 415)])
def test_invalid_upload_leaves_no_files_or_rows(client, settings, payload, status):
    response = upload(client, payload)
    assert response.status_code == status
    assert list(settings.upload_dir.iterdir()) == []
    assert client.get("/api/videos").json() == client.baseline


def test_file_size_limit(client, settings):
    response = upload(client, b"x" * (settings.max_upload_bytes + 1))
    assert response.status_code == 413
    assert list(settings.upload_dir.iterdir()) == []
    assert client.get("/api/videos").json() == client.baseline


def test_request_size_limit_without_content_length(client, settings):
    def chunks():
        yield (
            b"--video-boundary\r\n"
            b"Content-Disposition: form-data; name=\"file\"; filename=\"fish.mp4\"\r\n"
            b"Content-Type: video/mp4\r\n\r\n"
        )
        for _ in range(20):
            yield b"x" * (64 * 1024)
        yield b"\r\n--video-boundary--\r\n"

    response = client.post(
        "/api/videos",
        content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=video-boundary"},
    )
    assert response.status_code == 413
    assert list(settings.upload_dir.iterdir()) == []


def test_unknown_video_returns_404(client):
    video_id = uuid4()
    assert client.get(f"/api/videos/{video_id}").status_code == 404
    assert client.get(f"/api/videos/{video_id}/file").status_code == 404
    assert client.get("/api/videos/not-a-uuid").status_code == 422


def test_database_failure_removes_saved_file(client, settings, video_bytes, monkeypatch):
    def fail_commit(_session):
        raise SQLAlchemyError("Simulated database write failure")

    monkeypatch.setattr(Session, "commit", fail_commit)
    response = upload(client, video_bytes)
    assert response.status_code == 503
    assert list(settings.upload_dir.iterdir()) == []
    assert client.get("/api/videos").json() == client.baseline


def test_missing_stored_file_returns_404(client, settings, video_bytes):
    video = upload(client, video_bytes).json()
    (settings.upload_dir / video["id"]).unlink()
    assert client.get(video["file_url"]).status_code == 404


@pytest.mark.parametrize("container_format", ["matroska", "avi"])
def test_other_containers_and_missing_extension(client, container_format):
    payload = make_video(container_format)
    response = upload(client, payload, "camera_recording")
    assert response.status_code == 201, response.text
    assert client.get(response.json()["file_url"]).content == payload


def test_playlist_is_rejected(client, settings):
    payload = b"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nhttp://127.0.0.1/private.ts\n"
    response = upload(client, payload, "camera.m3u8")
    assert response.status_code == 415
    assert list(settings.upload_dir.iterdir()) == []
