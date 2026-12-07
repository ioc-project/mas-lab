#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab serve`` mounts the demo UI stream: the gallery at ``/`` and the ``/ws`` socket (``task demo-ui``)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from mas.lab.controller.fastapi_app import create_app
from mas.lab.controller.settings import ControllerSettings


def test_the_controller_app_serves_the_demo_ui_and_keeps_its_api() -> None:
    client = TestClient(create_app())
    index = client.get("/")
    assert index.status_code == 200 and "text/html" in index.headers["content-type"]
    assert client.get("/api/health").json() == {"status": "ok"}  # an API route is not shadowed by the catch-all
    assert client.get("/api/nope").status_code == 404  # an unknown API path is not the gallery
    with client.websocket_connect("/ws"):
        pass


def test_the_bearer_token_guards_the_demo_ui_pages() -> None:
    client = TestClient(create_app(ControllerSettings(token="t")))
    assert client.get("/").status_code == 401
    assert client.get("/", headers={"Authorization": "Bearer t"}).status_code == 200


def _hello(**extra):
    return {"subscribe": ["*"], **extra}


def _fake_ws(token: str | None, headers: dict[str, str] | None = None):
    from types import SimpleNamespace

    app = SimpleNamespace(state=SimpleNamespace(settings=ControllerSettings(token=token)))
    return SimpleNamespace(app=app, query_params={}, headers=headers or {})


def test_the_socket_needs_the_controller_token() -> None:
    import pytest
    from fastapi import HTTPException
    from mas.lab.controller.ui_stream.auth import authorize_ws

    with pytest.raises(HTTPException):
        authorize_ws(_fake_ws("t"), {"subscribe": ["*"]})
    with pytest.raises(HTTPException):
        authorize_ws(_fake_ws("t"), {"token": "wrong"})
    authorize_ws(_fake_ws("t"), {"token": "t"})
    authorize_ws(_fake_ws("t", {"authorization": "Bearer t"}), None)
    authorize_ws(_fake_ws(None), {})  # no token configured: open, loopback only


def test_the_socket_refuses_a_page_from_another_site() -> None:
    import pytest
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(create_app())
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws", headers={"origin": "https://evil.example"}),
    ):
        pass
    with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8090", "host": "127.0.0.1:8090"}):
        pass
