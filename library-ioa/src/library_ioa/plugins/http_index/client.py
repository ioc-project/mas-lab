#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""HTTP client for a static artifact index. No env reads."""

from __future__ import annotations

from urllib.parse import urljoin

import httpx
from mas.runtime.catalog.errors import NotFound, Unavailable
from mas.runtime.contracts.agent_comm import AgentCommError

from library_ioa.plugins.http_index.index import INDEX_NAME, load_index
from library_ioa.plugins.http_layer.pin import check_redirect

_TIMEOUT = 30.0


class HttpIndexClient:
    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        local: bool = False,
        http: httpx.Client | None = None,
    ) -> None:
        self.url = url.rstrip("/") + "/"
        self.headers = dict(headers or {})
        self.local = local
        if http is None:
            from library_ioa.plugins.http_layer.transport import HttpCallTransport

            self._transport = HttpCallTransport(
                url=self.url, headers=self.headers, pin=True, local=local, timeout=_TIMEOUT
            )
            http = self._transport.client
        self._http = http

    def index(self) -> list[dict]:
        payload = self.get_bytes(urljoin(self.url, INDEX_NAME))
        return load_index(payload)

    def get_bytes(self, url: str) -> bytes:
        current = url
        for _ in range(5):
            try:
                response = self._http.request("GET", current, headers=self.headers)
            except AgentCommError as exc:
                raise Unavailable(str(exc)) from exc
            except Unavailable:
                raise
            except Exception as exc:
                raise Unavailable(f"http-index request failed: {exc}") from exc
            if response.status_code in {301, 302, 303, 307, 308}:
                try:
                    current = check_redirect(
                        current,
                        response.headers.get("location") or "",
                        local=self.local,
                        had_credentials=bool(self.headers),
                    )
                except AgentCommError as exc:
                    raise Unavailable(str(exc)) from exc
                continue
            if response.status_code == 404:
                raise NotFound(f"http-index missing {current}")
            if response.status_code >= 400:
                raise Unavailable(f"http-index HTTP {response.status_code}")
            return response.content
        raise Unavailable("http-index too many redirects")
