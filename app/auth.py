"""Shared reviewer access gate, applied before upload parsing."""

import base64
import binascii
import secrets
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse


class ReviewerAccessMiddleware:
    def __init__(self, app, username: str, password: str):
        self.app = app
        self.username = username.encode("utf-8")
        self.password = password.encode("utf-8")

    def authenticated(self, authorization: str) -> bool:
        if len(authorization) > 4096:
            return False
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            username, password = base64.b64decode(value, validate=True).split(b":", 1)
        except (ValueError, binascii.Error):
            return False
        username_ok = secrets.compare_digest(username, self.username)
        password_ok = secrets.compare_digest(password, self.password)
        return username_ok and password_ok

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})

        headers = Headers(scope=scope)

        async def private_send(message):
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers["Cache-Control"] = "private, no-store"
                response_headers["X-Content-Type-Options"] = "nosniff"
                response_headers["Referrer-Policy"] = "no-referrer"
                response_headers["X-Frame-Options"] = "DENY"
                response_headers["X-Robots-Tag"] = "noindex, nofollow"
            await send(message)

        # The public endpoint must use HTTPS. HTTP is only for local access and
        # the loopback connection from cloudflared, which forwards HTTPS scheme.
        try:
            hostname = urlsplit("//" + headers.get("host", "")).hostname
        except ValueError:
            hostname = None
        if scope["scheme"] != "https" and hostname not in {"localhost", "127.0.0.1", "::1"}:
            return await JSONResponse(
                {"detail": "Use the HTTPS review link."}, status_code=400
            )(scope, receive, private_send)

        if not self.authenticated(headers.get("authorization", "")):
            response = JSONResponse(
                {"detail": "Reviewer sign-in required."},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Anemo review", charset="UTF-8"'},
            )
            return await response(scope, receive, private_send)

        # Browsers send Origin on form/XHR writes. Prevent another website from
        # using credentials cached by the browser to submit uploads (CSRF).
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get("origin")
            expected = f'{scope["scheme"]}://{headers.get("host", "")}'
            if headers.get("sec-fetch-site") == "cross-site" or (
                origin is not None and origin != expected
            ):
                return await JSONResponse(
                    {"detail": "Cross-site uploads are not allowed."}, status_code=403
                )(scope, receive, private_send)

        await self.app(scope, receive, private_send)
