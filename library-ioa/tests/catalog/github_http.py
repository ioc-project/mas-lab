#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""In-process GitHub REST subset. Tests only; no network."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


class GitHubFixture:
    def __init__(self, tree: dict[str, bytes], *, tags: list[str] | None = None, etag: str = '"tree-1"') -> None:
        self.tree = dict(tree)
        self.tags = list(tags or ["1.2.0", "1.1.0"])
        self.etag = etag
        self.rate_limited = False
        self.hits = 0
        self.server: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()

    def set_tree(self, tree: dict[str, bytes], *, etag: str | None = None) -> None:
        with self._lock:
            self.tree = dict(tree)
            if etag is not None:
                self.etag = etag

    def start(self) -> str:
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                with fixture._lock:
                    fixture.hits += 1
                    tree = dict(fixture.tree)
                    etag = fixture.etag
                    tags = list(fixture.tags)
                    rate = fixture.rate_limited
                if rate:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    return
                if self.headers.get("If-None-Match") == etag and "/git/trees/" in path:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                if path.endswith("/tags") or path.endswith("/tags/"):
                    payload: Any = [{"name": name} for name in tags]
                    self._json(200, payload, etag=etag)
                    return
                if "/git/trees/" in path:
                    blobs = [
                        {"path": name, "type": "blob", "size": len(data), "sha": "blob"}
                        for name, data in sorted(tree.items())
                    ]
                    self._json(200, {"tree": blobs, "truncated": False}, etag=etag)
                    return
                if "/contents/" in path:
                    rel = path.split("/contents/", 1)[1]
                    ref = (query.get("ref") or ["main"])[0]
                    del ref
                    data = tree.get(rel)
                    if data is None:
                        self._json(404, {"message": "not found"})
                        return
                    self._json(
                        200,
                        {
                            "encoding": "base64",
                            "content": base64.b64encode(data).decode("ascii"),
                            "size": len(data),
                        },
                    )
                    return
                self._json(404, {"message": "not found"})

            def _json(self, status: int, payload: Any, *, etag: str | None = None) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if etag:
                    self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        host, port = server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server = None
