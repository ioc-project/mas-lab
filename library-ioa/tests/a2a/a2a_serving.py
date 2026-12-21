#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A real A2A HTTP server on a loopback port for the tests of what the layers above it see."""

from __future__ import annotations

import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from a2a.helpers import new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict
from library_ioa.plugins.a2a.exposure import A2AExposure
from library_ioa.plugins.webserver import UvicornWebServer

SECRET = "the salary is 120k"
HEADERS = {"content-type": "application/json", "a2a-version": "1.0"}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def serve(inbound: Any) -> Iterator[str]:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    exposure = A2AExposure(
        endpoint={"protocol": "a2a", "usage": "listen", "url": url}, webserver=UvicornWebServer(), inbound=inbound
    )
    with serve_exposure(exposure) as served:
        yield served


@contextmanager
def serve_exposure(exposure: A2AExposure) -> Iterator[str]:
    port = exposure.port
    url = f"http://127.0.0.1:{port}"
    exposure._webserver = UvicornWebServer()

    def agent(prompt: str, **_: Any) -> dict[str, str]:
        return {"text": SECRET if "salary" in prompt else "the weather is fine"}

    handle = exposure.serve_background({"metadata": {"name": "desk"}, "spec": {"description": "desk"}}, agent)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        yield url
    finally:
        handle.close()


def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": "1", "method": method, "params": params}


def send_params(text: str, message_id: str) -> dict[str, Any]:
    message = new_text_message(text, role=Role.ROLE_USER)
    message.message_id = message_id
    return MessageToDict(SendMessageRequest(message=message))
