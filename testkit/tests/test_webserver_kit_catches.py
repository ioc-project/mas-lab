#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The webserver kit is mutation-tested: each broken server turns its named invariant red."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
import uvicorn
from library_ioa.plugins.webserver import UvicornHandle, UvicornWebServer
from mas.runtime.registry import get_registry
from mas.testkit.contracts.webserver import INVARIANTS, WebserverConformance, WebserverSubject, run_invariants


class Good(UvicornWebServer):
    """The reference: the library's uvicorn server."""


def _serve(app: Any, host: str, port: int, *, lifespan: str = "auto") -> UvicornHandle:
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="critical", lifespan=lifespan))
    server.install_signal_handlers = False
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return UvicornHandle(server=server, thread=thread)


class Truncates(Good):
    def serve_background(self, app, *, host, port):
        async def wrapped(scope, receive, send):
            async def cut(message):
                if message["type"] == "http.response.body":
                    message = {**message, "body": message["body"][:2000]}
                await send(message)

            await app(scope, receive, cut)

        return _serve(wrapped, host, port)


class NoStop(Good):
    def serve_background(self, app, *, host, port):
        handle = _serve(app, host, port)
        handle.close = lambda: None  # type: ignore[method-assign]
        return handle


class NoLifespan(Good):
    def serve_background(self, app, *, host, port):
        return _serve(app, host, port, lifespan="off")


class LeaksFailure(Good):
    def serve_background(self, app, *, host, port):
        async def wrapped(scope, receive, send):
            try:
                await app(scope, receive, send)
            except Exception as exc:
                if scope["type"] != "http":
                    raise
                await send({"type": "http.response.start", "status": 500, "headers": []})
                await send({"type": "http.response.body", "body": f"{exc!r}".encode()})

        return _serve(wrapped, host, port)


class Serial(Good):
    def serve_background(self, app, *, host, port):
        lock: list[asyncio.Lock] = []

        async def wrapped(scope, receive, send):
            if scope["type"] != "http":
                return await app(scope, receive, send)
            if not lock:
                lock.append(asyncio.Lock())
            async with lock[0]:
                await app(scope, receive, send)

        return _serve(wrapped, host, port)


class SharedApp(Good):
    current: Any = None

    def serve_background(self, app, *, host, port):
        type(self).current = app  # the latest application answers for every server

        async def wrapped(scope, receive, send):
            await type(self).current(scope, receive, send)

        return _serve(wrapped, host, port)


class Steals(Good):
    running: dict[int, UvicornHandle] = {}  # noqa: RUF012

    def serve_background(self, app, *, host, port):
        old = type(self).running.pop(port, None)
        if old is not None:
            old.close()
            time.sleep(0.3)
        handle = _serve(app, host, port)
        type(self).running[port] = handle
        return handle


class WaitsForClients(Good):
    def serve_background(self, app, *, host, port):
        handle = _serve(app, host, port)
        server = handle.server

        def close() -> None:
            if server.server_state.connections:  # waits for the client instead of closing it
                time.sleep(11)
            server.should_exit = True
            handle.thread.join(timeout=5)

        handle.close = close  # type: ignore[method-assign]
        return handle


class LeavesThread(Good):
    def serve_background(self, app, *, host, port):
        threading.Thread(target=threading.Event().wait, args=(30,), daemon=True, name="kit-leftover").start()
        return _serve(app, host, port)


class ReturnsAtOnce(Good):
    """serve_blocking that starts the server in the background and returns: the process would exit."""

    def serve_blocking(self, app, *, host, port):
        self.serve_background(app, host=host, port=port)


class IgnoresStop(Good):
    """serve_blocking that serves until killed: it ignores an interrupt and a terminate signal."""

    def serve_blocking(self, app, *, host, port):
        import signal

        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        self.serve_background(app, host=host, port=port)
        while True:
            time.sleep(0.1)


class SkipsLifespan(Good):
    """serve_blocking that ends on a signal, but without closing the application's lifespan."""

    def serve_blocking(self, app, *, host, port):
        import os
        import signal

        def stop(*_: Any) -> None:
            os._exit(0)

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        self.serve_background(app, host=host, port=port)
        while True:
            time.sleep(0.1)


class AllInterfaces(Good):
    """Listens on every interface whatever host it is given."""

    def serve_background(self, app, *, host, port):
        return _serve(app, "0.0.0.0", port)  # noqa: S104


class LoopbackOnly(Good):
    """Listens on loopback whatever host it is given."""

    def serve_background(self, app, *, host, port):
        return _serve(app, "127.0.0.1", port)


def verdict(plugin: type | None, inv_id: str) -> str:
    plugin = plugin or Good
    (row,) = run_invariants(WebserverSubject(plugin, plugin.__name__), [inv_id])
    return row[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL: dict[type, set[str]] = {
    NoStop: {"WS-03", "WS-06", "WS-07", "WS-08", "WS-09"},
    WaitsForClients: set(),
    SharedApp: {"WS-07"},
    Steals: set(),
}

# A server that cannot stop, or stalls closing, makes every other check wait out its delay.
NO_COLLATERAL_CHECK = {NoStop, WaitsForClients, ReturnsAtOnce, IgnoresStop, SkipsLifespan}

MUTANTS: list[tuple[type, str]] = [
    (Truncates, "WS-01"),
    (NoStop, "WS-02"),
    (NoLifespan, "WS-03"),
    (LeaksFailure, "WS-04"),
    (Serial, "WS-05"),
    (SharedApp, "WS-06"),
    (Steals, "WS-07"),
    (WaitsForClients, "WS-08"),
    (LeavesThread, "WS-09"),
    (ReturnsAtOnce, "WS-10"),
    (IgnoresStop, "WS-10"),
    (SkipsLifespan, "WS-10"),
    (AllInterfaces, "WS-11"),
    (LoopbackOnly, "WS-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(None, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    if cls in NO_COLLATERAL_CHECK:
        return
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(WebserverConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "webserver")


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
@pytest.mark.parametrize("name", _registered())
def test_registered_webserver_holds(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("webserver", name).load_class()
    (row,) = run_invariants(WebserverSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
