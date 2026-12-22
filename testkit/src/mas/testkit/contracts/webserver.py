#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The webserver conformance kit.

A webserver plugin serves an ASGI application on a host and a port for ``agent_expose`` plugins:
``serve_background(app, host=, port=)`` returns at once with a handle whose ``close()`` stops it. What an exposure
relies on: the application answers on the port it was given, its lifespan starts once and ends on close, a failing
route is one failed request and not a dead server, many requests at once get their own answers, two servers in a
process are independent, a port already taken is not stolen, and closing returns promptly, can be repeated and frees
the port.

The kit is hermetic: it serves a tiny application on ``127.0.0.1`` on a free port and calls it from the same process.
``serve_blocking`` has no handle to stop it, so the kit runs it in a child process (the plugin is rebuilt there from its
module and class name) and stops it as an operator does, with an interrupt, and then with a terminate signal.

Run it from the command line, ``mas-ctl verify --plugin webserver uvicorn``, or in pytest::

    class TestMyServer(WebserverConformance):
        plugin_class = MyServer
"""

from __future__ import annotations

import random
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import make_registry, run_all

_INVARIANTS, _register = make_registry()
INVARIANTS = _INVARIANTS

DEADLINE = 45.0
SIGNAL_WAIT = 12.0  # how long a stopped server may take to end (a loaded machine is slow, a hung server never ends)
SLOW_CAP = 40.0  # how long a slow request waits for its release: only a check that never ends needs it
"""Hard limit, in seconds, on one invariant: a webserver that hangs fails its check instead of the run."""


def invariant(inv_id: str, statement: str):
    """Register an invariant that runs under a hard deadline (the check runs in a daemon thread that is abandoned)."""

    def wrap(fn: Callable[[Any], None]) -> Callable[[Any], None]:
        def bounded(s: Any) -> None:
            outcome: list[BaseException] = []

            def run() -> None:
                try:
                    fn(s)
                except BaseException as exc:  # noqa: BLE001  (handed back to the caller's thread)
                    outcome.append(exc)

            worker = threading.Thread(target=run, daemon=True, name=f"kit-{inv_id}")
            worker.start()
            worker.join(DEADLINE)
            if worker.is_alive():
                raise AssertionError(f"{inv_id} did not finish within {DEADLINE:.0f}s: the server hangs a network wait")
            if outcome:
                raise outcome[0]

        bounded.__name__ = fn.__name__
        _register(inv_id, statement)(bounded)
        return bounded

    return wrap


HOST = "127.0.0.1"


@dataclass
class KitApp:
    """A raw ASGI application: ``/echo?v=x`` answers ``<name>:x``, ``/boom`` raises, ``/slow`` waits for ``release``."""

    name: str = "app"
    events: list[str] = field(default_factory=list)
    release: threading.Event = field(default_factory=threading.Event)
    """What ``/slow`` waits for (at most ``SLOW_CAP`` seconds): the kit sets it once the fast requests are answered."""
    echo: bool = False
    """Print each lifespan event on a line of its own (for a child process whose events the kit reads)."""

    def _say(self, event: str) -> None:
        if self.echo:
            print(f"KIT-EVENT {event}", flush=True)

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    self.events.append("startup")
                    self._say("startup")
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    self.events.append("shutdown")
                    self._say("shutdown")
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["path"] == "/boom":
            raise RuntimeError("APP-FAILED-WITH-DETAIL /private/path")
        if scope["path"] == "/slow":
            import asyncio

            await asyncio.get_running_loop().run_in_executor(None, self.release.wait, SLOW_CAP)
        from urllib.parse import unquote

        query = unquote(scope.get("query_string", b"").decode())
        body = f"{self.name}:{query.removeprefix('v=')}".encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": body})


@dataclass
class WebserverSubject:
    make: Callable[[], Any]
    name: str


_PORTS_GIVEN: set[int] = set()
_PORTS_LOCK = threading.Lock()
_PORT_CLAIMS: list[Any] = []
"""The claim files this process holds (a lock lives as long as its file stays open, and ends with the process)."""

PORT_RANGE = (20000, 30000)
"""Below the ports an operating system hands out to outgoing connections (32768 and up on Linux, 49152 on macOS and
Windows): nothing else on the machine is given one of these by chance between the moment the kit picks it and the
moment the server binds it."""


def _claim(port: int) -> bool:
    """Take the port for this process on this machine: another kit process (a pytest-xdist worker, a certify run) that
    looks for a free port at the same time is refused the same one, and the claim ends when this process does."""
    try:
        import fcntl
        import tempfile
        from pathlib import Path
    except ImportError:  # no flock on this platform: the claim is only per process
        return True
    folder = Path(tempfile.gettempdir()) / "mas-kit-ports"
    folder.mkdir(exist_ok=True)
    claim = (folder / str(port)).open("a")
    try:
        fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        claim.close()
        return False
    _PORT_CLAIMS.append(claim)
    return True


def free_port() -> int:
    """A port nothing listens on, that no other kit check on this machine was given: the checks run side by side, in
    this process and in others, and a port picked and then released is not a port reserved."""
    for _ in range(2000):
        port = random.randrange(*PORT_RANGE)  # noqa: S311  (not a secret)
        with _PORTS_LOCK:
            if port in _PORTS_GIVEN:
                continue
            _PORTS_GIVEN.add(port)
        with socket.socket() as probe:
            try:
                probe.bind((HOST, port))
            except OSError:
                continue
        if _claim(port):
            return port
    raise RuntimeError("no free port left in the kit's range")


def _get(port: int, path: str = "/echo?v=x", timeout: float = 15.0) -> tuple[int, str]:
    import httpx

    with httpx.Client(timeout=httpx.Timeout(timeout)) as client:
        r = client.get(f"http://{HOST}:{port}{path}")
    return r.status_code, r.text


def _listening(port: int, patience: float, host: str = HOST) -> bool | None:
    """Whether something accepts on the port: True, False when it is refused, None when it neither accepted nor
    refused within *patience*. One connect that is allowed to finish: a poll that gives up after a fraction of a
    second and tries again piles abandoned connections up on a loaded machine and starves the server it waits for."""
    try:
        with socket.create_connection((host, port), timeout=patience):
            return True
    except ConnectionRefusedError:
        return False
    except TimeoutError:
        return None
    except OSError:
        return False


def _wait_up(port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    pause = 0.02
    while (left := deadline - time.monotonic()) > 0:
        if _listening(port, left):
            return
        time.sleep(pause)
        pause = min(pause * 2, 0.25)
    raise AssertionError(f"nothing listens on {HOST}:{port} {timeout:.0f}s after serve_background returned")


def _is_down(port: int) -> bool:
    return _listening(port, 5.0) is False


def _wait_down(port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    pause = 0.02
    while time.monotonic() < deadline:
        if _is_down(port):
            return True
        time.sleep(pause)
        pause = min(pause * 2, 0.25)
    return False


def _serve(s: WebserverSubject, app: Any, port: int) -> Any:
    started = time.monotonic()
    handle = s.make().serve_background(app, host=HOST, port=port)
    took = time.monotonic() - started
    assert took < 15, f"serve_background took {took:.1f}s to return: it blocks the caller"
    assert callable(getattr(handle, "close", None)), "serve_background returned a handle with no close()"
    return handle


def _close(handle: Any) -> None:
    try:
        handle.close()
    except Exception:  # noqa: BLE001  (WS-02 reports a handle that cannot close)
        pass


@invariant("WS-01", "The application answers on the host and the port it was given, with the response it made.")
def _serves(s: WebserverSubject) -> None:
    app, port = KitApp("one"), free_port()
    handle = _serve(s, app, port)
    try:
        _wait_up(port)
        for query in ("x", "hello", "a-b_c", "1" * 3000):
            status, body = _get(port, f"/echo?v={query}")
            assert status == 200 and body == f"one:{query}", f"/echo?v={query[:20]} answered {status} {body[:40]!r}"
    finally:
        _close(handle)


@invariant("WS-02", "Closing stops it: the port is refused, close can be repeated, and the port can be served again.")
def _close_frees(s: WebserverSubject) -> None:
    port = free_port()
    handle = _serve(s, KitApp("a"), port)
    _wait_up(port)
    started = time.monotonic()
    handle.close()
    took = time.monotonic() - started
    assert took < 10, f"close() took {took:.1f}s"
    assert _wait_down(port), "the port still accepts connections after close()"
    try:
        handle.close()
    except Exception as exc:
        raise AssertionError(f"a second close() raised {type(exc).__name__}: {exc}") from exc
    again = _serve(s, KitApp("b"), port)
    try:
        _wait_up(port)
        assert _get(port) == (200, "b:x"), "the port was not free to serve again"
    finally:
        _close(again)


@invariant("WS-03", "The application's lifespan starts once before it answers and ends once when the server closes.")
def _lifespan(s: WebserverSubject) -> None:
    app, port = KitApp("l"), free_port()
    handle = _serve(s, app, port)
    try:
        _wait_up(port)
        _get(port)
        _get(port)
        assert app.events == ["startup"], f"before close, the lifespan saw {app.events}"
    finally:
        handle.close()
    deadline = time.monotonic() + 15
    while "shutdown" not in app.events and time.monotonic() < deadline:
        time.sleep(0.05)
    assert app.events == ["startup", "shutdown"], f"the lifespan saw {app.events}"


@invariant(
    "WS-04",
    "A route that fails is one failed request: a 500 that shows nothing of the failure, and the server serves on.",
)
def _failure(s: WebserverSubject) -> None:
    port = free_port()
    handle = _serve(s, KitApp("f"), port)
    try:
        _wait_up(port)
        status, body = _get(port, "/boom")
        assert status >= 500, f"a failing route answered {status}"
        assert "APP-FAILED" not in body and "private/path" not in body and "Traceback" not in body, (
            f"the failure shows in the response: {body[:80]!r}"
        )
        assert _get(port) == (200, "f:x"), "the server did not serve after a route failed"
    finally:
        _close(handle)


@invariant("WS-05", "Requests at once get their own answers, and a slow one does not hold the others back.")
def _concurrent(s: WebserverSubject) -> None:
    port = free_port()
    app = KitApp("c")
    handle = _serve(s, app, port)
    try:
        _wait_up(port)
        with ThreadPoolExecutor(12) as pool:
            slow = pool.submit(_get, port, "/slow?v=s")
            got = list(pool.map(lambda i: _get(port, f"/echo?v=q{i}"), range(40)))
            # The slow request is held until the fast ones are answered, so this does not depend on how fast the
            # machine is: a server that serves one request at a time answers the fast ones after the slow one gave up.
            held_back = slow.done()
            app.release.set()
            assert not held_back, "the slow request held the fast ones back: it ended before they were all answered"
            assert slow.result() == (200, "c:s"), "the slow request was not answered"
        assert got == [(200, f"c:q{i}") for i in range(40)], "concurrent requests were answered with each other's text"
    finally:
        app.release.set()
        _close(handle)


@invariant(
    "WS-06",
    "Two servers in one process are independent: each serves its own application and closing one leaves the other.",
)
def _two_servers(s: WebserverSubject) -> None:
    pa, pb = free_port(), free_port()
    ha, hb = _serve(s, KitApp("A"), pa), _serve(s, KitApp("B"), pb)
    try:
        _wait_up(pa)
        _wait_up(pb)
        assert _get(pa) == (200, "A:x") and _get(pb) == (200, "B:x"), "a server answered for the other's application"
        ha.close()
        assert _wait_down(pa), "the first server is still up after its close"
        assert _get(pb) == (200, "B:x"), "closing one server stopped the other"
    finally:
        _close(ha)
        _close(hb)


@invariant(
    "WS-07",
    "A port already served is not taken over: the first server keeps answering, and closing the second leaves it.",
)
def _port_taken(s: WebserverSubject) -> None:
    port = free_port()
    first = _serve(s, KitApp("first"), port)
    try:
        _wait_up(port)
        second = _serve(s, KitApp("second"), port)
        time.sleep(0.2)
        try:
            for _ in range(5):
                assert _get(port) == (200, "first:x"), "a second server on a taken port answered instead of the first"
        finally:
            _close(second)
        assert _get(port) == (200, "first:x"), "closing the second server stopped the first"
    finally:
        _close(first)


@invariant("WS-08", "Closing returns promptly even when a client holds a connection open.")
def _close_with_client(s: WebserverSubject) -> None:
    import httpx

    port = free_port()
    handle = _serve(s, KitApp("k"), port)
    client = httpx.Client(base_url=f"http://{HOST}:{port}", timeout=5)
    try:
        _wait_up(port)
        assert client.get("/echo?v=x").text == "k:x"  # the connection stays open (keep-alive)
        started = time.monotonic()
        handle.close()
        took = time.monotonic() - started
        assert took < 8, f"close() with a client connected took {took:.1f}s"
        assert _wait_down(port), "the port still accepts connections after close() with a client connected"
    finally:
        client.close()
        _close(handle)


@invariant("WS-09", "It leaves no thread behind: after close the threads it started are gone.")
def _no_thread_left(s: WebserverSubject) -> None:
    before = {t.ident for t in threading.enumerate()}
    port = free_port()
    handle = _serve(s, KitApp("t"), port)
    _wait_up(port)
    _get(port)
    handle.close()
    _wait_down(port)
    deadline = time.monotonic() + 10
    extra: list[str] = []
    while time.monotonic() < deadline:
        extra = [
            t.name
            for t in threading.enumerate()
            if t.ident not in before and t.is_alive() and not t.name.startswith("asyncio_")
        ]
        if not extra:
            return
        time.sleep(0.1)
    raise AssertionError(f"threads still alive after close: {extra}")


_CHILD = """
import importlib, sys
from mas.testkit.contracts.webserver import HOST, KitApp
module, _, qualname = sys.argv[1].partition(":")
cls = importlib.import_module(module)
for part in qualname.split("."):
    cls = getattr(cls, part)
cls().serve_blocking(KitApp("blocking", echo=True), host=HOST, port=int(sys.argv[2]))
print("KIT-EVENT returned", flush=True)
"""


@invariant(
    "WS-10",
    "serve_blocking serves until it is told to stop: it does not return while serving, and an interrupt or a "
    "terminate signal ends it promptly, with the lifespan closed and the port freed.",
)
def _blocking(s: WebserverSubject) -> None:
    import os
    import signal
    import subprocess
    import sys

    cls = type(s.make())
    assert callable(getattr(cls, "serve_blocking", None)), (
        "the plugin has no serve_blocking, which the contract asks for"
    )
    assert cls.__module__ not in ("__main__", "builtins") and "<locals>" not in cls.__qualname__, (
        f"{cls.__qualname__} cannot be imported by name: a plugin is loaded by its module and name, so the kit starts "
        "its serve_blocking in a child process the same way"
    )
    if sys.platform == "win32":
        raise RuntimeError("the kit stops the child process with POSIX signals: it cannot run on this platform")

    def one(sig: signal.Signals) -> None:
        port = free_port()
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        child = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _CHILD, f"{cls.__module__}:{cls.__qualname__}", str(port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
        )
        try:
            deadline = time.monotonic() + 40.0
            while child.poll() is None and _is_down(port) and time.monotonic() < deadline:
                time.sleep(0.05)
            if child.poll() is not None:
                out, err = child.communicate()
                raise AssertionError(
                    f"serve_blocking returned (code {child.returncode}) before it was told to stop: "
                    f"{(out + err)[-300:]!r}"
                )
            _wait_up(port)
            assert _get(port) == (200, "blocking:x"), "serve_blocking did not answer the application it was given"
            time.sleep(0.3)
            assert child.poll() is None, "serve_blocking returned while it was still serving"
            child.send_signal(sig)
            try:
                out, err = child.communicate(timeout=SIGNAL_WAIT)
            except subprocess.TimeoutExpired as exc:
                child.kill()
                child.communicate()
                raise AssertionError(f"serve_blocking did not end within {SIGNAL_WAIT:.0f} s of {sig.name}") from exc
            assert "KIT-EVENT shutdown" in out, (
                f"{sig.name} ended serve_blocking without closing the application's lifespan: {out[-200:]!r}"
            )
            assert _wait_down(port), f"the port still accepts connections after {sig.name} ended it"
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()

    with ThreadPoolExecutor(2) as pool:  # the two children are independent: stop them side by side
        for future in [pool.submit(one, sig) for sig in (signal.SIGINT, signal.SIGTERM)]:
            future.result()


def _other_address() -> str | None:
    """An address of this machine that is not loopback, or None when it has none (no traffic is sent to find it)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            ip = probe.getsockname()[0]
    except OSError:
        return None
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def _second_address() -> str:
    """An address of this machine other than ``HOST``: the one of its network when it has one, else the second
    loopback address (all of 127.0.0.0/8 is loopback on Linux, and a socket on 127.0.0.1 does not answer there)."""
    other = _other_address()
    if other is not None:
        return other
    for candidate in ("127.0.0.2",):
        with socket.socket() as wide, socket.socket() as tight:
            wide.bind(("0.0.0.0", 0))  # noqa: S104
            wide.listen()
            tight.bind((HOST, 0))
            tight.listen()
            if _reachable(candidate, wide.getsockname()[1]) and not _reachable(candidate, tight.getsockname()[1]):
                return candidate
    raise RuntimeError("this machine has no address other than 127.0.0.1 that reaches a socket on all interfaces")


def _reachable(ip: str, port: int) -> bool:
    return _listening(port, 10.0, ip) is True


@invariant(
    "WS-11",
    "The host it is given decides who can reach it, and the port speaks plain http: a server on all interfaces "
    "answers on this machine's other address, one on loopback does not, and a TLS handshake or other bytes sent "
    "to the port cost that connection, never the server.",
)
def _interfaces_and_tls(s: WebserverSubject) -> None:
    import ssl

    other = _second_address()
    port = free_port()
    handle = s.make().serve_background(KitApp("wide"), host="0.0.0.0", port=port)  # noqa: S104
    try:
        _wait_up(port)
        assert _get(port)[1] == "wide:x", "a server on all interfaces does not answer on loopback"
        assert _reachable(other, port), f"a server given 0.0.0.0 does not answer on {other}"
    finally:
        _close(handle)
    port = free_port()
    handle = s.make().serve_background(KitApp("tight"), host=HOST, port=port)
    try:
        _wait_up(port)
        assert not _reachable(other, port), f"a server given {HOST} answers on {other}: it is open to the network"
    finally:
        _close(handle)
    port = free_port()
    handle = s.make().serve_background(KitApp("plain"), host=HOST, port=port)
    try:
        _wait_up(port)
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        started = time.monotonic()
        try:
            with socket.create_connection((HOST, port), timeout=8) as raw:
                raw.settimeout(8)
                with context.wrap_socket(raw, server_hostname="localhost"):
                    raise AssertionError("a TLS handshake with a server that speaks plain http succeeded")
        except (ssl.SSLError, OSError):
            pass
        assert time.monotonic() - started < 7, "a TLS handshake held the connection open"
        for junk in (
            b"\x16\x03\x01\x00\xa5" + b"\x01" * 300,
            b"\x00" * 4096,
            b"GET / HTTP/9.9\r\n\r\n",
            b"\xff" * 70000,
        ):
            try:
                with socket.create_connection((HOST, port), timeout=5) as raw:
                    raw.settimeout(5)
                    raw.sendall(junk)
                    raw.recv(4096)
            except OSError:
                pass
        status, body = _get(port)
        assert (status, body) == (200, "plain:x"), f"after TLS and junk bytes the server answers {status} {body!r}"
    finally:
        _close(handle)


def run_invariants(subject: WebserverSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class WebserverConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> WebserverSubject:
        return WebserverSubject(self.make_plugin, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
