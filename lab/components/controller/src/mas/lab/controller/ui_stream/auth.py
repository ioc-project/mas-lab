#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Token + TLS gate for the demo-ui stream plane."""

from __future__ import annotations

import hmac
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, WebSocket
from mas.lab.ui_ingest import ui_ingest_token
from mas.runtime import hostenv
from mas.runtime.secrets import is_loopback_host
from starlette.datastructures import Headers

_PROTECTED_PREFIXES = (
    "/api/ingest",
    "/api/commands",
    "/api/stream",
    "/api/plots",
    "/ws",
)
CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; "
    "frame-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


def ssl_enabled() -> bool:
    cert = str(hostenv.get("MAS_DEMO_UI_SSL_CERTFILE") or "").strip()
    key = str(hostenv.get("MAS_DEMO_UI_SSL_KEYFILE") or "").strip()
    return bool(cert and key)


def ssl_uvicorn_kwargs() -> dict[str, str]:
    if not ssl_enabled():
        return {}
    return {
        "ssl_certfile": str(hostenv.get("MAS_DEMO_UI_SSL_CERTFILE") or "").strip(),
        "ssl_keyfile": str(hostenv.get("MAS_DEMO_UI_SSL_KEYFILE") or "").strip(),
    }


def assert_ui_bind(host: str) -> None:
    """Refuse a non-loopback bind that has no TLS or no token."""
    if is_loopback_host(host):
        return
    if not ssl_enabled():
        raise RuntimeError("TLS is required for a non-loopback mas-lab serve bind")
    if not ui_ingest_token():
        raise RuntimeError("secret ui-ingest is required for a non-loopback mas-lab serve bind")


def token_from_headers(headers: Headers | dict[str, str] | None, extra: str | None = None) -> str:
    if extra:
        return str(extra)
    if headers is None:
        return ""
    raw = str(headers.get("authorization") or headers.get("Authorization") or "")
    if raw.lower().startswith("bearer "):
        raw = raw[7:]
    raw = raw.strip()
    if raw:
        return raw
    return str(headers.get("x-mas-token") or headers.get("X-Mas-Token") or "").strip()


def token_from_request(request: Request) -> str:
    query = str(request.query_params.get("token") or "").strip()
    return token_from_headers(request.headers, query or None)


def check_token(provided: str, expected: str) -> bool:
    if not expected:
        return False
    return hmac.compare_digest(str(provided or ""), str(expected))


def _expected_tokens(app: Any) -> list[str]:
    """Tokens that open the stream plane: the ``ui-ingest`` secret and the controller's own bearer."""
    controller_token = getattr(getattr(getattr(app, "state", None), "settings", None), "token", None)
    return [t for t in (ui_ingest_token(), controller_token) if t]


def _matches_any(provided: str, expected: list[str]) -> bool:
    return any([check_token(provided, e) for e in expected])


def authorize_http(request: Request) -> None:
    expected = _expected_tokens(request.app)
    if not expected:
        return
    if not _matches_any(token_from_request(request), expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def authorize_ws(ws: WebSocket, hello: dict[str, Any] | None = None) -> None:
    expected = _expected_tokens(ws.app)
    if not expected:
        return
    query = str(ws.query_params.get("token") or "").strip()
    provided = token_from_headers(ws.headers, query or None)
    if hello and not provided:
        provided = str(hello.get("token") or hello.get("authorization") or "").strip()
        if provided.lower().startswith("bearer "):
            provided = provided[7:].strip()
    if not _matches_any(provided, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def origin_allowed(ws: WebSocket) -> bool:
    """Refuse a page from another site: a browser sends ``Origin`` on a socket, and no CORS check applies."""
    origin = str(ws.headers.get("origin") or "").strip()
    if not origin:
        return True  # not a browser page (a script or the CLI)
    if urlsplit(origin).netloc == str(ws.headers.get("host") or ""):
        return True
    allowed = getattr(getattr(getattr(ws.app, "state", None), "settings", None), "cors_allow_origins", None) or []
    return origin in allowed


def path_is_protected(path: str) -> bool:
    raw = str(path or "")
    return any(
        raw == prefix or raw.startswith(prefix + "/") or raw.startswith(prefix + "?") for prefix in _PROTECTED_PREFIXES
    )


def ingest_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    token = ui_ingest_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def security_headers() -> dict[str, str]:
    return {
        "Content-Security-Policy": CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
