#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The optional capabilities of a protocol provider, and the typed failure it raises.

A provider (an LLM endpoint, a tool server, an agent link) may offer two things beyond its calls:

``listing``
    ``async listing() -> Sequence[str]``: the names it serves, asked of the provider itself (the models of an endpoint,
    the tools of a server, the skills of an agent card, the peers of a link). It is exactly a directory
    :data:`~mas.runtime.contracts.provider_directory.Scanner`, so ``provider.listing`` is handed to
    ``ProviderDirectoryContract.declare`` as it is. A provider that cannot list raises :class:`ScanUnsupported`.

``probe``
    ``async probe() -> Probe``: a cheap check, never raising: a failure is the answer (``ok=False``). The breaker's
    half-open probe and the directory's refresh timer use it, not a real call.

Both are optional (:func:`can_list`, :func:`can_probe`) and off unless a caller asks: a provider that has them behaves
as before for every call it served.

A failure of a provider call surfaces as a :class:`ClassifiedFailure` whose ``sent`` says whether the request left the
caller (:func:`request_sent`): a refused connection or a failed name lookup ran nothing at the peer (``sent`` False,
so any route may be tried next); a timeout after the request went out may have run it (``sent`` True).
:func:`typed_failure` builds it from whatever the transport raised.
"""

from __future__ import annotations

import errno
import socket
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.provider_directory import Scanner
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.classify import classify_http_exception, safe_exception_text

CAPABILITY_NAMES = ("listing", "probe")

_TYPED = ContextVar("mas_typed_failures", default=False)


def typed_requested() -> bool:
    """Whether the caller of this provider call asked for typed failures (a route stage did): a provider whose
    ``typed_errors`` is off raises a :class:`ClassifiedFailure` for this call all the same."""
    return _TYPED.get()


@contextmanager
def requesting_typed() -> Iterator[None]:
    """Within the block, provider calls raise typed failures. A route stage opens it around the call it sends to a
    route: it is the layer that decides, from ``sent``, whether another route may run the call, so the route's
    provider must say it. The provider's own ``typed_errors`` switch stays for a caller that has no route stage."""
    token = _TYPED.set(True)
    try:
        yield
    finally:
        _TYPED.reset(token)


# errno values of a connection that never opened: nothing reached the peer
_NEVER_OPENED = frozenset(
    {errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.ENETDOWN, errno.EHOSTDOWN}
)


@dataclass(frozen=True)
class Probe:
    """The answer of a health check: it worked, how long it took, and why not when it did not."""

    ok: bool
    latency_s: float = 0.0
    error: str = ""


def can_list(provider: Any) -> bool:
    """Whether *provider* offers ``listing``."""
    return callable(getattr(provider, "listing", None))


def can_probe(provider: Any) -> bool:
    """Whether *provider* offers ``probe``."""
    return callable(getattr(provider, "probe", None))


def scanner_of(provider: Any) -> Scanner | None:
    """The directory scanner of *provider* (its ``listing``), or ``None`` when it cannot list."""
    return provider.listing if can_list(provider) else None


async def probe_of(provider: Any, *, timeout_s: float | None = None) -> Probe:
    """Probe *provider* and never raise: a provider with no ``probe`` is not known to be down, so it is ``ok``; a
    probe that raises or runs past *timeout_s* is a failed one."""
    import asyncio

    if not can_probe(provider):
        return Probe(ok=True)
    started = time.monotonic()
    try:
        if timeout_s is None:
            got = await provider.probe()
        else:
            async with asyncio.timeout(timeout_s):
                got = await provider.probe()
    except Exception as exc:  # noqa: BLE001 - a probe that raises is a failed probe
        return Probe(
            ok=False, latency_s=time.monotonic() - started, error=safe_exception_text(exc) or type(exc).__name__
        )
    return got if isinstance(got, Probe) else Probe(ok=bool(got), latency_s=time.monotonic() - started)


async def timed_probe(check: Callable[[], Awaitable[Any]]) -> Probe:
    """Run *check* (a cheap request) and answer a :class:`Probe`: the time it took, or the failure it raised."""
    started = time.monotonic()
    try:
        await check()
    except Exception as exc:  # noqa: BLE001 - the failure is the answer
        return Probe(
            ok=False, latency_s=time.monotonic() - started, error=safe_exception_text(exc) or type(exc).__name__
        )
    return Probe(ok=True, latency_s=time.monotonic() - started)


def _walk(exc: BaseException) -> Iterator[BaseException]:
    """*exc* and what it came from, outermost first, into the members of an exception group."""
    seen: set[int] = set()
    todo: list[BaseException] = [exc]
    while todo:
        current = todo.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        members = getattr(current, "exceptions", None)
        if isinstance(members, (tuple, list)):
            todo.extend(m for m in members if isinstance(m, BaseException))
        for link in (current.__cause__, current.__context__):
            if link is not None:
                todo.append(link)


def mark_unsent(exc: BaseException) -> BaseException:
    """Say that *exc* ended the call before the request left (a check that failed, a key that was missing): its
    ``sent`` is False, and so is the one of any failure built from it. Returns *exc*."""
    exc.request_left = False  # type: ignore[attr-defined]
    if isinstance(exc, ClassifiedFailure):
        exc.sent = False
    return exc


def request_sent(exc: BaseException) -> bool:
    """Whether the request had left the caller when *exc* happened.

    False for what happens before the first byte goes out: a refused or unreachable connection, a name that does not
    resolve, a timeout while connecting or while waiting for a connection of the pool, a failure of the handshake.
    True for everything else (a timeout waiting for the answer, a dropped stream, an HTTP status): the peer may have run
    it. The outermost failure that says which decides."""
    import httpx

    for err in _walk(exc):
        if (isinstance(err, ClassifiedFailure) and err.sent is False) or getattr(err, "request_left", True) is False:
            return False
        if isinstance(err, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, socket.gaierror)):
            return False
        if isinstance(err, ConnectionRefusedError):
            return False
        if isinstance(err, OSError) and err.errno in _NEVER_OPENED:
            return False
        if isinstance(
            err,
            (
                httpx.ReadTimeout,
                httpx.WriteTimeout,
                httpx.ReadError,
                httpx.WriteError,
                httpx.RemoteProtocolError,
                httpx.HTTPStatusError,
                ConnectionResetError,
                BrokenPipeError,
            ),
        ):
            return True
    return True


def typed_failure(exc: BaseException, *, message: str = "", sent: bool | None = None) -> ClassifiedFailure:
    """*exc* as a :class:`ClassifiedFailure`, ``sent`` set from where it happened (or *sent*, when the caller knows).

    A failure that is already typed is returned as it is, its ``sent`` kept unless *sent* says otherwise. The text is
    the safe one (never the peer's body, url or key)."""
    if isinstance(exc, ClassifiedFailure):
        failure = exc
    else:
        text = message or f"request failed: {safe_exception_text(exc) or type(exc).__name__}"
        failure = _classified(exc, text)
        failure.sent = request_sent(exc)
    if sent is not None:
        failure.sent = sent
    return failure


def _classified(exc: BaseException, text: str) -> ClassifiedFailure:
    for err in _walk(exc):
        if isinstance(err, (ConnectionRefusedError, socket.gaierror)) or (
            isinstance(err, OSError) and err.errno in _NEVER_OPENED
        ):
            return ClassifiedFailure(text, failure_class=FailureClass.UNAVAILABLE, code="CONNECT")
        if isinstance(err, TimeoutError):  # asyncio.TimeoutError is the same class
            return ClassifiedFailure(text, failure_class=FailureClass.TRANSIENT, code="TIMEOUT")
        if isinstance(err, (ConnectionResetError, BrokenPipeError, ConnectionError)):
            return ClassifiedFailure(text, failure_class=FailureClass.TRANSIENT, code="TRANSPORT")
    import httpx

    for err in _walk(exc):
        if isinstance(err, httpx.HTTPError):
            return classify_http_exception(err, message=text)
    return classify_http_exception(exc, message=text)


def names_of(items: Sequence[Any]) -> tuple[str, ...]:
    """The distinct non-empty names of *items* (text, or objects with a ``name``), in order."""
    out: dict[str, None] = {}
    for item in items:
        name = (
            item
            if isinstance(item, str)
            else getattr(item, "name", None) or (item.get("name") if isinstance(item, dict) else None)
        )
        if isinstance(name, str) and name.strip():
            out[name.strip()] = None
    return tuple(out)
