"""Media inspection and conversion run in bounded child processes."""

import json
import math
import subprocess
import sys
from pathlib import Path

from fastapi import HTTPException

from app.config import PROJECT_DIR, Settings


FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,"
    "ogg,flv,asf,h264,hevc,m4v,mjpeg"
)
MEMORY_BYTES = 2 * 1024**3


def _worker_limits(max_file_bytes: int, cpu_seconds: int) -> None:
    # Linux home deployment: bounds native decoder/encoder memory, CPU and output.
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (max_file_bytes, max_file_bytes))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _inspect(path: Path, max_pixels: int, max_seconds: int) -> dict:
    import av

    av.logging.set_level(av.logging.PANIC)
    with av.open(
        str(path),
        options={"protocol_whitelist": "file", "format_whitelist": FORMATS, "enable_drefs": "0"},
    ) as container:
        if not container.streams.video:
            raise ValueError("The file does not contain a video stream.")
        stream = container.streams.video[0]
        if stream.width <= 0 or stream.height <= 0 or stream.width * stream.height > max_pixels:
            raise ValueError("Video dimensions are missing or exceed the supported resolution.")
        if stream.average_rate and float(stream.average_rate) > 120:
            raise ValueError("Videos above 120 frames per second are not supported.")
        duration = None
        if stream.duration is not None and stream.time_base is not None:
            duration = float(stream.duration * stream.time_base)
        elif container.duration is not None:
            duration = container.duration / av.time_base
        if duration is not None and (not math.isfinite(duration) or duration < 0 or duration > max_seconds):
            raise ValueError(f"Videos must be no longer than {max_seconds // 60} minutes.")
        frame = next(container.decode(stream), None)
        if frame is None:
            raise ValueError("The video does not contain a readable frame.")
        if frame.width * frame.height > max_pixels:
            raise ValueError("Video resolution exceeds the supported limit.")
        formats = set(container.format.name.split(","))
        with path.open("rb") as source:
            header = source.read(4096)
        if "webm" in formats and b"\x42\x82\x84webm" in header:
            content_type = "video/webm"
        elif "matroska" in formats:
            content_type = "video/x-matroska"
        elif "mp4" in formats or "mov" in formats:
            content_type = "video/quicktime" if container.metadata.get("major_brand", "").strip() == "qt" else "video/mp4"
        else:
            content_type = next(
                (mime for name, mime in {
                    "avi": "video/x-msvideo", "mpegts": "video/mp2t",
                    "mpeg": "video/mpeg", "ogg": "video/ogg", "flv": "video/x-flv",
                    "asf": "video/x-ms-asf",
                }.items() if name in formats),
                "application/octet-stream",
            )
        return {
            "width": frame.width,
            "height": frame.height,
            "duration_seconds": duration,
            "content_type": content_type,
        }


def inspect_video(path: Path, settings: Settings) -> dict:
    try:
        result = subprocess.run(
            [
                sys.executable, "-m", "app.videos.media", "inspect",
                str(path.resolve()), str(settings.max_video_pixels),
                str(settings.max_video_duration_seconds),
            ],
            cwd=PROJECT_DIR, capture_output=True, text=True, timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(422, "Video inspection took too long. Try a shorter clip.") from exc
    if result.returncode:
        # Worker diagnostics are deliberately not returned to the browser.
        raise HTTPException(415, "The file is not a supported, readable video within the duration and resolution limits.")
    return json.loads(result.stdout)


def create_preview(source: Path, target: Path, settings: Settings) -> None:
    temporary = target.with_suffix(".preview.part")
    try:
        result = subprocess.run(
            [
                sys.executable, "-m", "app.videos.media", "convert",
                str(source.resolve()), str(temporary.resolve()),
                str(settings.max_preview_mb * 1024**2),
                str(settings.preview_timeout_seconds),
                str(settings.max_video_duration_seconds),
            ],
            cwd=PROJECT_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=settings.preview_timeout_seconds,
        )
        if result.returncode or not temporary.is_file():
            raise HTTPException(422, "This video could not be prepared for playback. Try a shorter clip or another format.")
        if temporary.stat().st_size >= settings.max_preview_mb * 1024**2:
            raise HTTPException(413, "The playback copy exceeds the storage limit. Try a shorter clip.")
        inspect_video(temporary, settings)
        temporary.replace(target)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(422, "Preparing playback took too long. Try a shorter clip.") from exc
    finally:
        temporary.unlink(missing_ok=True)


def _main() -> None:
    mode, source, *args = sys.argv[1:]
    if mode == "inspect":
        _worker_limits(1024**2, 15)
        print(json.dumps(_inspect(Path(source), int(args[0]), int(args[1]))))
        return
    if mode != "convert":
        raise ValueError("Unknown media operation")
    import os
    import imageio_ffmpeg

    target, max_bytes, timeout, max_seconds = args
    executable = imageio_ffmpeg.get_ffmpeg_exe()
    _worker_limits(int(max_bytes), int(timeout))
    # exec replaces this bounded worker; a parent timeout kills the encoder too.
    os.execv(executable, [
        executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
        "-max_alloc", str(64 * 1024**2), "-threads", "2",
        "-protocol_whitelist", "file", "-format_whitelist", FORMATS,
        "-i", source, "-map", "0:v:0", "-map", "0:a:0?",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-vf", "fps=30,scale=w=min(1280\\,iw):h=min(720\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-threads", "2", "-filter_threads", "1",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000",
        "-t", str(int(max_seconds) + 1), "-fs", max_bytes,
        "-movflags", "+faststart", "-f", "mp4", target,
    ])


if __name__ == "__main__":
    try:
        _main()
    except Exception:
        sys.exit(1)
