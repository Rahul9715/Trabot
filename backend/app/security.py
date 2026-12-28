"""Checks applied to every request before any route runs."""
from __future__ import annotations

import json
import math
import re
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from . import auth

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
DEFAULT_BODY = 1024 * 1024
BODY_LIMITS = {"/api/backtest/run": 20 * 1024 * 1024}   # inline candles
AUTH_BODY = 8 * 1024
# Only bodies that might hold a non-finite number get the slower full check.
_SUSPECT = re.compile(rb"NaN|Infinity|[eE]\+?[0-9]{3}|[0-9]{300}|\x00")
HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
           (b"x-frame-options", b"DENY"), (b"referrer-policy", b"no-referrer"),
           (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")]


def same_origin(conn: HTTPConnection) -> bool:
    """Browsers always send Origin on cross-site writes and WebSockets; other clients may omit it."""
    origin = conn.headers.get("origin")
    if origin is None:
        return conn.headers.get("sec-fetch-site", "same-origin") in {"same-origin", "none"}
    return urlsplit(origin).netloc.lower() == conn.headers.get("host", "").lower() != ""


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number too large")
    return value


def _reject_constant(name: str):
    raise ValueError(f"{name} is not a number")


class SecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            return await self._websocket(scope, receive, send)
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                ours = {name for name, _ in HEADERS}
                message = {**message, "headers": [h for h in message.get("headers", []) if h[0].lower() not in ours] + HEADERS}
            await send(message)

        async def refuse(status: int, detail: str):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send_with_headers)

        conn, path, method = HTTPConnection(scope), scope["path"], scope["method"]
        if method not in SAFE_METHODS and not same_origin(conn):
            return await refuse(403, "Request from another website refused.")
        if (method, path) not in auth.PUBLIC:
            try:
                session = auth.authenticate(conn.cookies)
            except Exception:
                return await refuse(503, "The login database is unavailable.")
            if session is None:
                return await refuse(401, "Sign in first.")
            scope.setdefault("state", {})["session"] = session

        if method in SAFE_METHODS:
            return await self.app(scope, receive, send_with_headers)
        limit = AUTH_BODY if path.startswith("/api/auth/") else BODY_LIMITS.get(path, DEFAULT_BODY)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > limit:
                return await refuse(413, "That request is too large.")
            if not message.get("more_body"):
                break
        if _SUSPECT.search(body):
            try:
                json.loads(bytes(body), parse_float=_finite, parse_int=_finite, parse_constant=_reject_constant)
            except ValueError:
                return await refuse(400, "The request contains invalid JSON or a number that is not finite.")

        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send_with_headers)

    async def _websocket(self, scope, receive, send):
        conn = HTTPConnection(scope)
        try:
            allowed = same_origin(conn) and auth.authenticate(conn.cookies)
        except Exception:
            allowed = None
        if not allowed:
            await receive()
            return await send({"type": "websocket.close", "code": 4401})

        async def send_while_signed_in(message):
            # A stream can outlive its session, so check again before each message.
            if message["type"] == "websocket.send" and not auth.authenticate(conn.cookies):
                await send({"type": "websocket.close", "code": 4401})
                raise RuntimeError("Session ended")
            await send(message)

        try:
            await self.app(scope, receive, send_while_signed_in)
        except RuntimeError as exc:
            if str(exc) != "Session ended":
                raise
