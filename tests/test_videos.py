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


def make_video(container_format="mp4", frames=3):
    output = io.BytesIO()
    with av.open(output, mode="w", format=container_format) as container:
        stream = container.add_stream("mpeg4", rate=24)
        stream.width = stream.height = 32
        stream.pix_fmt = "yuv420p"
        for _ in range(frames):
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
        first["id"], second["id"], first["id"] + ".mp4", second["id"] + ".mp4"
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


def test_playback_is_h264_and_supports_seeking(client, video_bytes):
    video = upload(client, video_bytes).json()
    response = client.get(video["playback_url"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("video/mp4")
    with av.open(io.BytesIO(response.content)) as container:
        assert container.streams.video[0].codec_context.name == "h264"
        assert next(container.decode(video=0)).width == 32
    partial = client.get(video["playback_url"], headers={"Range": "bytes=0-31"})
    assert partial.status_code == 206
    assert partial.content == response.content[:32]
    original = client.get(video["file_url"])
    assert original.content == video_bytes
    assert original.headers["content-disposition"].startswith("attachment")


def test_legacy_video_gets_playback_copy(client, settings, video_bytes):
    video = upload(client, video_bytes).json()
    preview = settings.upload_dir / (video["id"] + ".mp4")
    preview.unlink()
    assert client.get(video["playback_url"]).status_code == 200
    assert preview.is_file()


def test_server_reports_upload_limits(client, settings):
    result = client.get("/api/videos/limits")
    assert result.status_code == 200
    assert result.json()["max_file_bytes"] == settings.max_upload_bytes
    assert result.json()["parallel_uploads"] == settings.max_concurrent_uploads


def test_wrong_request_type_and_multiple_files_are_rejected(client, settings, video_bytes):
    assert client.post("/api/videos", content=video_bytes, headers={"Content-Type": "video/mp4"}).status_code == 415
    response = client.post("/api/videos", files=[
        ("file", ("one.mp4", video_bytes, "video/mp4")),
        ("file", ("two.mp4", video_bytes, "video/mp4")),
    ])
    assert response.status_code == 400
    assert list(settings.upload_dir.iterdir()) == []


def test_spoofed_video_mime_is_rejected(client, settings):
    response = client.post("/api/videos", files={
        "file": ("film.mp4", b"<html><script>alert(1)</script></html>", "video/mp4")
    })
    assert response.status_code == 415
    assert list(settings.upload_dir.iterdir()) == []


def test_concurrency_limit_releases_capacity(client, settings, video_bytes):
    settings.max_concurrent_uploads = 1
    with client.app.state.upload_limits.reserve():
        response = upload(client, video_bytes)
        assert response.status_code == 429
        assert response.headers["retry-after"] == "5"
        assert list(settings.upload_dir.iterdir()) == []
    assert upload(client, video_bytes).status_code == 201
    assert client.app.state.upload_limits.active == 0


def test_storage_quota_rejects_upload(client, settings, video_bytes):
    settings.max_storage_mb = 1
    response = upload(client, video_bytes)
    assert response.status_code == 507
    assert list(settings.upload_dir.iterdir()) == []


def test_rate_limit(client, settings, video_bytes):
    settings.max_uploads_per_minute = 1
    assert upload(client, video_bytes).status_code == 201
    assert upload(client, video_bytes).status_code == 429


def test_resolution_limit_rejects_video(client, settings, video_bytes):
    settings.max_video_pixels = 100
    assert upload(client, video_bytes).status_code == 415
    assert list(settings.upload_dir.iterdir()) == []


def test_duration_limit_rejects_video(client, settings):
    settings.max_video_duration_seconds = 1
    assert upload(client, make_video(frames=48)).status_code == 415
    assert list(settings.upload_dir.iterdir()) == []


def test_processing_timeout_cleans_up(client, settings, video_bytes, monkeypatch):
    from app.videos import media
    import subprocess

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("media inspection", 15)

    monkeypatch.setattr(media.subprocess, "run", timeout)
    assert upload(client, video_bytes).status_code == 422
    assert list(settings.upload_dir.iterdir()) == []
    assert client.app.state.upload_limits.active == 0


def test_audio_survives_preview_conversion(client, tmp_path):
    import imageio_ffmpeg
    import subprocess

    path = tmp_path / "with-audio.mp4"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=24",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        str(path),
    ], check=True, timeout=15)
    response = upload(client, path.read_bytes())
    assert response.status_code == 201, response.text
    preview = client.get(response.json()["playback_url"]).content
    with av.open(io.BytesIO(preview)) as container:
        assert len(container.streams.audio) == 1
        assert next(container.decode(audio=0)).samples > 0


def test_disk_reservations_include_other_incoming_uploads(client, settings, monkeypatch):
    from app.videos import limits
    from fastapi import HTTPException
    from types import SimpleNamespace

    settings.max_preview_mb = 1
    settings.max_storage_mb = 10
    monkeypatch.setattr(limits.shutil, "disk_usage", lambda _: SimpleNamespace(free=517 * 1024**2))
    guard = client.app.state.upload_limits
    with guard.reserve(1024**2):
        with pytest.raises(HTTPException) as error:
            with guard.reserve(1024**2):
                pass
        assert error.value.status_code == 507
        assert "free disk space" in error.value.detail
    assert guard.reserved == guard.reserved_temp == guard.active == 0


def test_authenticated_upload_and_playback(app_factory, settings, video_bytes):
    from pydantic import SecretStr

    settings.reviewer_password = SecretStr("a-long-synthetic-test-password")
    with TestClient(app_factory(), base_url="http://127.0.0.1") as protected:
        protected.auth = ("reviewer", "a-long-synthetic-test-password")
        response = upload(protected, video_bytes)
        assert response.status_code == 201
        video = response.json()
        assert protected.get(video["file_url"]).content == video_bytes
        playback = protected.get(video["playback_url"], headers={"Range": "bytes=0-31"})
        assert playback.status_code == 206
        assert playback.headers["cache-control"] == "private, no-store"
        protected.auth = None
        assert protected.get(video["file_url"]).status_code == 401
        assert protected.get(video["playback_url"]).status_code == 401
