#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pin DNS at request time on the http layer. Catalog and later durable execution share this."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.secrets.loopback import is_loopback_host

_PRIVATE_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


@dataclass(frozen=True)
class PinnedUrl:
    """A URL whose DNS answers were recorded at check time."""

    url: str
    host: str
    addresses: tuple[str, ...]
    local: bool = False


def catalog_host(host: str | None) -> str:
    """Lowercased host without brackets or a trailing dot."""
    return (host or "").strip().strip("[]").lower().rstrip(".")


def same_http_origin(left: str, right: str) -> bool:
    a, b = urlsplit(left), urlsplit(right)
    if (a.scheme or "").lower() != (b.scheme or "").lower():
        return False
    if catalog_host(a.hostname) != catalog_host(b.hostname):
        return False
    return _effective_port(a) == _effective_port(b)


def require_same_origin(base: str, url: str) -> str:
    """Refuse a fetch whose origin is not *base* (scheme, host, and port)."""
    if not same_http_origin(base, url):
        raise AgentCommError("http transport: fetch must stay on the same origin")
    return url


def pin_http_url(url: str, *, local: bool = False) -> PinnedUrl:
    """Refuse a non-http(s) URL and pin the addresses looked up now.

    A later connect must use these addresses, not a second DNS lookup: a name
    that is public at check time must not be followed to a private address.
    """
    parts = urlsplit(str(url or "").strip())
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise AgentCommError(f"http transport: url must be http(s), not {scheme or 'missing scheme'}")
    host = catalog_host(parts.hostname)
    if not host:
        raise AgentCommError("http transport: url has no host")
    addresses = _resolve_addresses(host)
    if not local:
        if not addresses or any(_ip_is_private(addr) for addr in addresses):
            raise AgentCommError(f"http transport: refusing private host {host}")
    return PinnedUrl(url=str(url).strip(), host=host, addresses=addresses, local=local)


def check_redirect(
    from_url: str,
    to_url: str,
    *,
    local: bool = False,
    had_credentials: bool = False,
) -> str:
    """Validate one redirect hop. Credentials never follow a host change."""
    absolute = urljoin(from_url, to_url)
    pin_http_url(absolute, local=local)
    src = urlsplit(from_url)
    dst = urlsplit(absolute)
    if had_credentials and catalog_host(src.hostname) != catalog_host(dst.hostname):
        raise AgentCommError("http transport: refusing to send credentials to a different host after a redirect")
    return absolute


def pinned_transport(*, local: bool, sync: bool, **kwargs: Any) -> httpx.BaseTransport | httpx.AsyncBaseTransport:
    """The httpx transport that pins each request's host at send time."""
    if sync:
        return PinnedHTTPTransport(local=local, **kwargs)
    return AsyncPinnedHTTPTransport(local=local, **kwargs)


class PinnedHTTPTransport(httpx.HTTPTransport):
    """Connect only to the addresses looked up for this request. The Host header stays the original name."""

    def __init__(self, *, local: bool = False, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._local = local

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return super().handle_request(_pinned_request(request, local=self._local))


class AsyncPinnedHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self, *, local: bool = False, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._local = local

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await super().handle_async_request(_pinned_request(request, local=self._local))


def _pinned_request(request: httpx.Request, *, local: bool) -> httpx.Request:
    pinned = pin_http_url(str(request.url), local=local)
    if not pinned.addresses:
        raise AgentCommError("http transport: url has no pinned addresses")
    host = catalog_host(request.url.host)
    if host != catalog_host(pinned.host):
        raise AgentCommError("http transport: request host is not the pinned host")
    ip = pinned.addresses[0]
    if catalog_host(ip) == host:
        return request
    headers = httpx.Headers(request.headers)
    raw_netloc = request.url.netloc
    netloc = raw_netloc.decode("ascii") if isinstance(raw_netloc, bytes) else str(raw_netloc)
    headers["host"] = netloc
    extensions = dict(request.extensions)
    if request.url.scheme == "https":
        extensions["sni_hostname"] = host
    return httpx.Request(
        request.method,
        request.url.copy_with(host=ip),
        headers=headers,
        content=request.content,
        extensions=extensions,
    )


def _effective_port(parts: SplitResult) -> int:
    if parts.port:
        return int(parts.port)
    scheme = (parts.scheme or "").lower()
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return 0


def _resolve_addresses(host: str) -> tuple[str, ...]:
    if is_loopback_host(host) or host.lower() in {"localhost", "metadata.google.internal"}:
        try:
            ipaddress.ip_address(host.strip("[]"))
            return (host.strip("[]"),)
        except ValueError:
            pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return ()
    seen: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        addr = str(sockaddr[0])
        if addr not in seen:
            seen.append(addr)
    return tuple(seen)


def _ip_is_private(value: str) -> bool:
    if is_loopback_host(value) or value.lower() in {"localhost", "metadata.google.internal"}:
        return True
    try:
        addr = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return True
    if any(addr in net for net in _PRIVATE_NETS):
        return True
    return bool(addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast)
