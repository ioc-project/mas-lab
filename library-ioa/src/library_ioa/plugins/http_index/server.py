#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Serve a folder as a static HTTP index. Doubles as the test fixture."""

from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mas.runtime.aio import new_thread

from library_ioa.plugins.http_index.index import write_index


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def serve_directory(root: Path, *, host: str = "127.0.0.1", port: int = 0, rebuild: bool = True) -> ThreadingHTTPServer:
    if rebuild:
        write_index(root)
    handler = partial(_Handler, directory=str(root.resolve()))
    server = ThreadingHTTPServer((host, port), handler)
    thread = new_thread(target=server.serve_forever, name="http-index", daemon=True)
    thread.start()
    server.thread = thread  # type: ignore[attr-defined]
    return server


def server_url(server: ThreadingHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}/"
