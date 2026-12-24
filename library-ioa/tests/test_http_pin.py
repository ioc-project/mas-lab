#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pin-at-request on the http layer: private hosts, DNS rewrite, same origin."""

from __future__ import annotations

import socket

import httpx
import pytest
from library_ioa.plugins.http_layer.pin import (
    PinnedHTTPTransport,
    check_redirect,
    pin_http_url,
    require_same_origin,
)
from mas.runtime.contracts.agent_comm import AgentCommError


def test_file_scheme_is_refused() -> None:
    with pytest.raises(AgentCommError, match="http"):
        pin_http_url("file:///etc/passwd")


def test_loopback_needs_local() -> None:
    with pytest.raises(AgentCommError, match="private"):
        pin_http_url("http://127.0.0.1:9/")
    pin_http_url("http://127.0.0.1:9/", local=True)


def test_unresolved_host_is_refused() -> None:
    with pytest.raises(AgentCommError, match="private"):
        pin_http_url("https://this-host-does-not-exist.invalid/skills")


def test_pin_records_the_lookup_and_connect_uses_that_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(host: str, *args: object, **kwargs: object) -> list:
        del host, args, kwargs
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))]

    monkeypatch.setattr("library_ioa.plugins.http_layer.pin.socket.getaddrinfo", fake_getaddrinfo)
    pinned = pin_http_url("https://example.com/skills")
    assert pinned.addresses == ("8.8.8.8",)
    seen: dict[str, str] = {}

    def fake_handle(self: object, request: httpx.Request) -> httpx.Response:
        del self
        seen["host"] = str(request.url.host)
        seen["header"] = str(request.headers.get("host"))
        return httpx.Response(200, request=request)

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", fake_handle)
    transport = PinnedHTTPTransport(local=False)
    transport.handle_request(httpx.Request("GET", "https://example.com/skills"))
    assert seen["host"] == "8.8.8.8"
    assert seen["header"].startswith("example.com")


def test_pin_rewrites_an_ipv6_address(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_getaddrinfo(host: str, *args: object, **kwargs: object) -> list:
        del host, args, kwargs
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:4860:4860::8888", 0, 0, 0))]

    monkeypatch.setattr("library_ioa.plugins.http_layer.pin.socket.getaddrinfo", fake_getaddrinfo)

    def fake_handle(self: object, request: httpx.Request) -> httpx.Response:
        del self
        seen["host"] = str(request.url.host)
        return httpx.Response(200, request=request)

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", fake_handle)
    transport = PinnedHTTPTransport(local=False)
    transport.handle_request(httpx.Request("GET", "https://example.com/skills"))
    assert seen["host"] == "2001:4860:4860::8888"


def test_credentials_do_not_follow_a_host_change() -> None:
    with pytest.raises(AgentCommError, match="credentials"):
        check_redirect("https://8.8.8.8/x", "https://1.1.1.1/y", had_credentials=True)


def test_index_fetch_must_stay_on_the_index_host() -> None:
    with pytest.raises(AgentCommError, match="origin"):
        require_same_origin("https://index.example/skills/", "https://evil.example/SKILL.md")
    assert (
        require_same_origin("https://index.example/skills/", "https://index.example/skills/pdf/SKILL.md")
        == "https://index.example/skills/pdf/SKILL.md"
    )
