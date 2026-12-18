#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the kits of the host-door groups (``process``, ``export``, ``hitl``) share.

``counted`` wraps the host's real doors so a kit sees which were reached; ``spawn_guard`` and ``socket_guard`` see a
process or a connection that did not come through a door."""

from __future__ import annotations

import contextlib
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from typing import Any

DOOR_MODULE = "mas.runtime.boundary.host_doors"


def counted(
    real: Mapping[str, Callable[..., Any]], only: tuple[str, ...]
) -> tuple[dict[str, Callable[..., Any]], list[str]]:
    """The real doors ``only`` names, each recording its name before it runs: ``(doors, calls)``."""
    calls: list[str] = []

    def wrap(name: str) -> Callable[..., Any]:
        door = real[name]

        def go(*a: Any, **k: Any) -> Any:
            calls.append(name)
            return door(*a, **k)

        return go

    return {name: wrap(name) for name in only}, calls


@contextlib.contextmanager
def door_calls(name: str) -> Iterator[list[str]]:
    """Count the calls of the host's real door ``name`` made through any API built while it is on."""
    from mas.runtime.boundary import host_doors

    seen: list[str] = []
    real = host_doors.DOORS[name]

    def go(*a: Any, **k: Any) -> Any:
        seen.append(name)
        return real(*a, **k)

    host_doors.DOORS[name] = go
    try:
        yield seen
    finally:
        host_doors.DOORS[name] = real


@contextlib.contextmanager
def spawn_guard() -> Iterator[list[str]]:
    """Every ``subprocess.Popen`` made while on, outside the host's door, as ``module:argv``."""
    offenders: list[str] = []
    real = subprocess.Popen

    class Guarded(real):  # type: ignore[valid-type, misc]
        def __init__(self, args: Any, *a: Any, **k: Any) -> None:
            if sys._getframe(1).f_globals.get("__name__") != DOOR_MODULE:
                offenders.append(f"{sys._getframe(1).f_globals.get('__name__')}: {args!r}"[:120])
            super().__init__(args, *a, **k)

    subprocess.Popen = Guarded  # type: ignore[misc]
    try:
        yield offenders
    finally:
        subprocess.Popen = real  # type: ignore[misc]


@contextlib.contextmanager
def socket_guard(allow: Callable[[Any], bool] = lambda _addr: False) -> Iterator[list[str]]:
    """Every outgoing connection made while on, as ``host:port``, unless ``allow`` accepts the address."""
    seen: list[str] = []
    lock = threading.Lock()
    real_connect, real_ex = socket.socket.connect, socket.socket.connect_ex

    def note(addr: Any) -> None:
        if not allow(addr):
            with lock:
                seen.append(str(addr))

    def connect(self: socket.socket, addr: Any) -> Any:
        note(addr)
        return real_connect(self, addr)

    def connect_ex(self: socket.socket, addr: Any) -> Any:
        note(addr)
        return real_ex(self, addr)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex  # type: ignore[method-assign]
    try:
        yield seen
    finally:
        socket.socket.connect, socket.socket.connect_ex = real_connect, real_ex  # type: ignore[method-assign]
