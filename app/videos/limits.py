"""Admission limits apply before the multipart parser consumes upload bodies."""

import asyncio
import math
import shutil
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager

from fastapi import HTTPException
from starlette.responses import JSONResponse

from app.config import Settings


class UploadLimits:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.lock = threading.Lock()
        self.active = 0
        self.reserved = 0
        self.reserved_temp = 0
        self.recent = deque()
        self.active_keys = set()

    @contextmanager
    def reserve(self, incoming_bytes: int = 0, key: str | None = None):
        settings = self.settings
        reservation = incoming_bytes + settings.max_preview_mb * 1024**2
        with self.lock:
            now = time.monotonic()
            while self.recent and self.recent[0] <= now - 60:
                self.recent.popleft()
            if len(self.recent) >= settings.max_uploads_per_minute:
                wait = max(1, math.ceil(60 - (now - self.recent[0])))
                raise HTTPException(429, "Too many uploads. Wait a minute and retry.", headers={"Retry-After": str(wait)})
            if self.active >= settings.max_concurrent_uploads or (key is not None and key in self.active_keys):
                raise HTTPException(429, "The server is processing other videos. Please retry shortly.", headers={"Retry-After": "5"})
            used = 0
            for path in settings.upload_dir.iterdir():
                try:
                    if path.is_file():
                        used += path.stat().st_size
                except FileNotFoundError:
                    pass  # Another upload may have just renamed its temporary file.
            if used + self.reserved + reservation > settings.max_storage_mb * 1024**2:
                raise HTTPException(507, "The video storage limit has been reached. Contact the app owner.")
            # Allow for parser temporary files as well as saved originals/previews.
            needed = self.reserved + self.reserved_temp + reservation + incoming_bytes + 512 * 1024**2
            if min(
                shutil.disk_usage(settings.upload_dir).free,
                shutil.disk_usage(tempfile.gettempdir()).free,
            ) < needed:
                raise HTTPException(507, "There is not enough free disk space for another video.")
            self.active += 1
            self.reserved += reservation
            self.reserved_temp += incoming_bytes
            self.recent.append(now)
            if key is not None:
                self.active_keys.add(key)
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1
                self.reserved -= reservation
                self.reserved_temp -= incoming_bytes
                self.active_keys.discard(key)


class UploadAdmissionMiddleware:
    def __init__(self, app, limits: UploadLimits):
        self.app = app
        self.limits = limits

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") != "/api/videos":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        content_type = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if content_type != b"multipart/form-data":
            return await JSONResponse({"detail": "Use a multipart video upload."}, status_code=415)(scope, receive, send)
        maximum = self.limits.settings.max_upload_bytes
        incoming = maximum
        if b"content-length" in headers:
            try:
                length = int(headers[b"content-length"])
            except ValueError:
                return await JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)(scope, receive, send)
            if length < 0:
                return await JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)(scope, receive, send)
            if length > maximum + 64 * 1024:
                return await JSONResponse({"detail": "The upload request is too large."}, status_code=413)(scope, receive, send)
            # Reserve the full permitted file size, not an untrusted header value.

        started = time.monotonic()
        async def bounded_receive():
            remaining = 300 - (time.monotonic() - started)
            if remaining <= 0:
                raise HTTPException(408, "The upload took too long. Please retry.")
            try:
                return await asyncio.wait_for(receive(), timeout=min(30, remaining))
            except TimeoutError as exc:
                raise HTTPException(408, "The upload stalled. Please retry.") from exc

        try:
            with self.limits.reserve(incoming):
                await self.app(scope, bounded_receive, send)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)(scope, receive, send)
