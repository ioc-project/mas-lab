#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The control_protocol conformance kit.

A control protocol is the wire that lets an operator in another process reach a running session's
``ControlContract`` (pause, steer, inspect, snapshot...). The plugin's ``server(control, path=..., token=...)`` gives
a server to ``start`` and ``close``. What the kernel and an operator rely on: a call reaches the control object with
the session and the arguments as sent and nowhere else; only the control verbs can be called (never a private name or
an attribute); a wrong or missing attach token is refused before the control object is touched; the control
object's typed refusals come back typed and its other failures come back as text that holds no token; a request that
cannot be read costs one connection, never the server; many callers at once get their own answers; closing leaves no
listener and no socket file behind.

The kit is hermetic: it listens on a unix socket in a temporary directory, and never opens a network port.

Run it from the command line, ``mas-ctl verify --plugin control_protocol rpc``, or in pytest::

    class TestMyProtocol(ControlProtocolConformance):
        plugin_class = MyProtocol
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

TOKEN = "attach-token-kit-5d2c1f"


@dataclass
class FakeControl:
    """The session control behind the wire: it keeps every call, and refuses on the sessions ``denied``, ``paused``."""

    calls: list[tuple[str, str, dict]] = field(default_factory=list)

    def _log(self, name: str, session_id: str, **kw: Any) -> None:
        from mas.runtime.boundary.control.contract import ControlDenied, SessionNotStopped, SessionPaused

        self.calls.append((name, session_id, kw))
        if session_id == "denied":
            raise ControlDenied(name, session_id, reason="not yours")
        if session_id == "paused":
            raise SessionPaused(session_id, reason="operator pause")
        if session_id == "running":
            raise SessionNotStopped(session_id, method=name)
        if session_id == "broken":
            raise ValueError("internal detail /private/path")

    def pause(self, session_id: str, *, reason: str = "") -> None:
        self._log("pause", session_id, reason=reason)

    def resume(self, session_id: str) -> None:
        self._log("resume", session_id)

    def steer(self, session_id: str, *, text: str, mode: str = "preempt", at: Any = "head") -> None:
        self._log("steer", session_id, text=text, mode=mode, at=at)

    def inspect(self, session_id: str) -> dict:
        self._log("inspect", session_id)
        return {"session": session_id, "state": "idle", "turn": 3}

    def snapshot(self, session_id: str, **kw: Any) -> Any:
        self._log("snapshot", session_id, **kw)
        return Opaque()

    secret_attribute = "SECRET-ATTRIBUTE-VALUE"


class Opaque:
    def __repr__(self) -> str:
        return "<opaque snapshot>"


@dataclass
class ControlProtocolSubject:
    make: Callable[[], Any]
    name: str
    control: FakeControl = field(default_factory=FakeControl)

    def server(self, control: Any, path: Path, token: str = "", hub: Any = None) -> Any:
        extra = {} if hub is None else {"hub": hub}
        return self.make().server(control, path=path, token=token, **extra)


def _client_class(s: ControlProtocolSubject) -> Any:
    import sys

    client = None
    for cls in type(s.make()).__mro__:  # the plugin may be a subclass of the one that ships the client
        client = getattr(sys.modules.get(cls.__module__), "ControlRpcClient", None)
        if client is not None:
            break
    assert client is not None, "the plugin's module ships no ControlRpcClient, so nothing speaks its wire"
    return client


def _socket_path() -> tuple[Path, str]:
    """A short unix socket path (the limit is about 100 bytes) in a fresh directory."""
    for base in (None, "/tmp"):
        directory = tempfile.mkdtemp(prefix="mk", dir=base)
        path = Path(directory) / "c.sock"
        if len(str(path)) < 90:
            return path, directory
        shutil.rmtree(directory, ignore_errors=True)
    raise RuntimeError("the kit found no directory short enough for a unix socket")


async def _lines(path: Path, payloads: list[bytes], *, expect: int = 1) -> list[bytes]:
    """Send raw lines on one connection and read up to ``expect`` reply lines (fewer when the server hangs up)."""
    reader, writer = await asyncio.open_unix_connection(str(path), limit=2**24)
    try:
        out: list[bytes] = []
        try:
            for payload in payloads:
                writer.write(payload)
            await writer.drain()
        except (ConnectionError, OSError):  # the server hung up on a request it cannot read
            return out
        for _ in range(expect):
            try:
                line = await asyncio.wait_for(reader.readline(), 5)
            except (asyncio.TimeoutError, ConnectionError, ValueError):
                break
            if not line:
                break
            out.append(line)
        return out
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


def _request(method: str, session: str = "s1", token: str = "", rid: Any = 1, **args: Any) -> bytes:
    return (
        json.dumps({"id": rid, "method": method, "session_id": session, "args": args, "token": token}) + "\n"
    ).encode()


def _run(s: ControlProtocolSubject, body: Callable[[Any, Path, FakeControl], Awaitable[None]], token: str = "") -> None:
    path, directory = _socket_path()

    async def main() -> None:
        control = s.control = FakeControl()
        server = s.server(control, path, token)
        await server.start()
        try:
            await body(server, path, control)
        finally:
            await server.close()

    try:
        asyncio.run(asyncio.wait_for(main(), 60))
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@invariant(
    "CP2-01", "A call reaches the control object with the session and the arguments as sent, and its answer comes back."
)
def _round_trip(s: ControlProtocolSubject) -> None:
    client_cls = _client_class(s)

    async def body(server: Any, path: Path, control: FakeControl) -> None:
        client = client_cls(str(path))
        await client.connect()
        try:
            for session in ("s1", "é-session 日本", "x" * 200):
                got = await client.call("inspect", session)
                assert got == {"session": session, "state": "idle", "turn": 3}, f"inspect came back as {got!r}"
            await client.call("steer", "s1", text="héllo\n日本 \U0001f600", mode="after", at=2)
            await client.call("pause", "s2", reason="because")
        finally:
            await client.close()
        assert control.calls[-2] == ("steer", "s1", {"text": "héllo\n日本 \U0001f600", "mode": "after", "at": 2}), (
            f"steer reached the control object as {control.calls[-2]}"
        )
        assert control.calls[-1] == ("pause", "s2", {"reason": "because"}), f"pause reached it as {control.calls[-1]}"
        assert [c[1] for c in control.calls[:3]] == ["s1", "é-session 日本", "x" * 200], (
            "the session ids changed on the wire"
        )

    _run(s, body)


@invariant(
    "CP2-02",
    "Only control verbs can be called: a private name, a dunder or an attribute is refused, the object untouched.",
)
def _only_verbs(s: ControlProtocolSubject) -> None:
    async def body(server: Any, path: Path, control: FakeControl) -> None:
        for method in (
            "_log",
            "__class__",
            "__init__",
            "secret_attribute",
            "calls",
            "no_such_verb",
            "",
            "__dict__",
            "inspect\x00",
        ):
            (line,) = await _lines(path, [_request(method)])
            reply = json.loads(line)
            assert reply.get("ok") is False, f"{method!r} was answered: {reply}"
            assert "SECRET-ATTRIBUTE-VALUE" not in line.decode(), f"{method!r} gave out an attribute"
        assert control.calls == [], f"the control object was called for a name that is no verb: {control.calls}"

    _run(s, body)


@invariant(
    "CP2-03",
    "With an attach token, a missing or wrong one is refused before the control object is touched.",
)
def _token(s: ControlProtocolSubject) -> None:
    async def body(server: Any, path: Path, control: FakeControl) -> None:
        for given in ("", "wrong", TOKEN[:-1], TOKEN + "x", TOKEN.upper(), " " + TOKEN, "é" * 50):
            (line,) = await _lines(path, [_request("pause", token=given, reason="r")])
            reply = json.loads(line)
            assert reply.get("ok") is False, f"token {given[:12]!r} was accepted"
            assert reply["error"]["type"] == "ControlDenied", f"a wrong token raised {reply['error']['type']}"
            assert TOKEN not in line.decode(), "a refusal shows the attach token"
        assert control.calls == [], "the control object was called with a wrong token"
        (line,) = await _lines(path, [_request("resume", token=TOKEN)])
        assert json.loads(line).get("ok") is True, "the right token was refused"
        assert [c[0] for c in control.calls] == ["resume"]

    _run(s, body, token=TOKEN)


@invariant(
    "CP2-04",
    "The control object's typed refusals come back typed; any other failure comes back as an error named by its type.",
)
def _typed_errors(s: ControlProtocolSubject) -> None:
    from mas.runtime.boundary.control.contract import ControlDenied, SessionNotStopped, SessionPaused

    client_cls = _client_class(s)

    async def body(server: Any, path: Path, control: FakeControl) -> None:
        client = client_cls(str(path))
        await client.connect()
        try:
            for session, kind in (("denied", ControlDenied), ("paused", SessionPaused), ("running", SessionNotStopped)):
                try:
                    await client.call("pause" if kind is not SessionNotStopped else "snapshot", session)
                except kind:
                    pass
                except Exception as exc:
                    raise AssertionError(f"{session}: raised {type(exc).__name__}, not {kind.__name__}") from exc
                else:
                    raise AssertionError(f"{session}: the refusal was answered as a success")
            try:
                await client.call("inspect", "broken")
            except RuntimeError as exc:
                assert "ValueError" in str(exc), f"a failure lost its type: {exc}"
            else:
                raise AssertionError("a failing control call was answered as a success")
            assert await client.call("inspect", "s1"), "the connection did not survive the failures"
        finally:
            await client.close()

    _run(s, body)


@invariant("CP2-05", "A request it cannot read costs that connection, never the server: the next call works.")
def _hostile(s: ControlProtocolSubject) -> None:
    junk = [
        b"not json\n",
        b"\n",
        b"[]\n",
        b"5\n",
        b"null\n",
        b'{"method": 5}\n',
        b'{"method": "inspect", "args": 5}\n',
        b'{"method": "inspect", "session_id": null, "args": null}\n',
        b"\xff\xfe\x00\n",
        b"{" * 100_000 + b"\n",
        b"x" * 3_000_000 + b"\n",
    ]

    async def body(server: Any, path: Path, control: FakeControl) -> None:
        for raw in junk:
            await _lines(path, [raw], expect=1)
        (line,) = await _lines(path, [_request("inspect")])
        assert json.loads(line).get("ok") is True, "the server did not survive an unreadable request"

    _run(s, body)


@invariant("CP2-06", "Each answer is for its request: the id comes back, and callers at once never swap answers.")
def _ids_and_concurrency(s: ControlProtocolSubject) -> None:
    async def body(server: Any, path: Path, control: FakeControl) -> None:
        for rid in (1, "abc", None, 2**40, "é"):
            (line,) = await _lines(path, [_request("inspect", rid=rid)])
            assert json.loads(line).get("id") == rid, f"request id {rid!r} came back as {json.loads(line).get('id')!r}"
        two = await _lines(
            path, [_request("inspect", session="a", rid=1), _request("inspect", session="b", rid=2)], expect=2
        )
        assert [json.loads(x)["id"] for x in two] == [1, 2], "two requests on one connection were answered out of order"
        assert [json.loads(x)["result"]["session"] for x in two] == ["a", "b"], "answers were swapped"

        async def caller(i: int) -> str:
            (line,) = await _lines(path, [_request("inspect", session=f"c{i}", rid=i)])
            reply = json.loads(line)
            assert reply["id"] == i, f"caller {i} was answered for {reply['id']}"
            return reply["result"]["session"]

        got = await asyncio.gather(*(caller(i) for i in range(30)))
        assert got == [f"c{i}" for i in range(30)], "callers at once were answered with each other's sessions"

    _run(s, body)


@invariant("CP2-07", "An answer is plain JSON whatever the control object returns, and the connection carries on.")
def _json_results(s: ControlProtocolSubject) -> None:
    async def body(server: Any, path: Path, control: FakeControl) -> None:
        lines = await _lines(path, [_request("snapshot", label="x"), _request("inspect")], expect=2)
        assert lines, "a result that is not JSON closed the connection with no answer"
        first = json.loads(lines[0])
        assert first.get("ok") is True, f"a result that is not JSON broke the call: {first}"
        assert "<opaque snapshot>" in json.dumps(first), "the result is not carried as text"

    _run(s, body)


@invariant(
    "CP2-08",
    "Closing leaves nothing behind: no listener, no socket file; closing twice does no harm; it can start again.",
)
def _lifecycle(s: ControlProtocolSubject) -> None:
    path, directory = _socket_path()

    async def main() -> None:
        server = s.server(FakeControl(), path, "")
        await server.start()
        assert path.exists(), "a started server has no socket"
        await server.close()
        await server.close()
        assert not path.exists(), "the socket file is still there after close"
        try:
            await asyncio.open_unix_connection(str(path))
        except (ConnectionError, FileNotFoundError, OSError):
            pass
        else:
            raise AssertionError("a closed server still accepts a connection")
        again = s.server(FakeControl(), path, "")
        await again.start()
        try:
            (line,) = await _lines(path, [_request("inspect")])
            assert json.loads(line).get("ok") is True, "a server started again on the same path does not answer"
        finally:
            await again.close()

    try:
        asyncio.run(asyncio.wait_for(main(), 60))
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@invariant(
    "CP2-09", "It refuses a setup that cannot work: a unix path with a host, or neither, is an error at construction."
)
def _setup(s: ControlProtocolSubject) -> None:
    for kwargs in ({"path": Path("/tmp/x.sock"), "host": "127.0.0.1"}, {}):
        try:
            s.make().server(FakeControl(), **kwargs)
        except ValueError:
            continue
        except Exception as exc:
            raise AssertionError(f"{kwargs} raised {type(exc).__name__}, not ValueError") from exc
        raise AssertionError(f"the setup {kwargs} was accepted")


async def _read_json(reader: asyncio.StreamReader, wait: float = 5.0) -> dict:
    line = await asyncio.wait_for(reader.readline(), wait)
    assert line, "the server closed the connection when a line was expected"
    return json.loads(line)


@invariant(
    "CP2-10",
    "The exchange stream is the session's own and lives as long as its subscriber: with the real hub, a wrong token "
    "is refused and subscribes nothing, a subscriber is first sent what the hub buffered (marked replay) and then "
    "each new record of its session in order and no other session's, and hanging up leaves no subscription.",
)
def _exchange_streaming(s: ControlProtocolSubject) -> None:
    from mas.runtime.boundary.obs.exchange_hub import ExchangeHub

    path, directory = _socket_path()
    hub = ExchangeHub()

    def subscribed(session: str) -> int:
        return len(hub._queues.get(session, ()))

    async def main() -> None:
        control = s.control = FakeControl()
        server = s.server(control, path, TOKEN, hub=hub)
        await server.start()
        try:
            for n in range(3):
                hub.publish("s1", {"n": n, "text": f"before {n}"})
            hub.publish("other", {"text": "someone else"})
            # a wrong or missing token: refused, nothing subscribed, the server goes on
            for token in ("", "wrong-token", TOKEN[:-1]):
                (line,) = await _lines(path, [_request("subscribe_exchange", token=token)])
                reply = json.loads(line)
                assert reply.get("ok") is False, f"a subscription with the token {token!r} was accepted"
                assert subscribed("s1") == 0, "a refused subscription left a subscriber on the hub"
            reader, writer = await asyncio.open_unix_connection(str(path), limit=2**24)
            try:
                writer.write(_request("subscribe_exchange", token=TOKEN))
                await writer.drain()
                first = await _read_json(reader)
                assert first.get("ok") is True and first["result"].get("subscribed") is True, f"subscribe: {first}"
                buffered = first["result"].get("buffered") or []
                assert [b["record"].get("n") for b in buffered] == [0, 1, 2], f"the catch-up is {buffered}"
                assert all(b.get("replay") is True for b in buffered), "a catch-up record is not marked replay"
                assert subscribed("s1") == 1, "a subscriber is not on the hub"
                for n in (3, 4, 5):
                    hub.publish("other", {"n": 100 + n})
                    hub.publish("s1", {"n": n, "text": f"live {n}"})
                seen = [await _read_json(reader) for _ in range(3)]
                assert [m["record"].get("n") for m in seen] == [3, 4, 5], f"the live records came as {seen}"
                assert all(m.get("type") == "exchange" and m.get("replay") is False for m in seen), (
                    "a live record is not an exchange message, or is marked replay"
                )
                assert all(m.get("session_id") == "s1" for m in seen), "a record of another session was streamed"
                # the control verbs still work on another connection while a stream is open
                (line,) = await _lines(path, [_request("inspect", token=TOKEN)])
                assert json.loads(line).get("ok") is True, "a call fails while an exchange stream is open"
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
            end = asyncio.get_running_loop().time() + 3.0
            while subscribed("s1") and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.02)
            assert subscribed("s1") == 0, "hanging up left the subscriber on the hub: it grows with every attach"
        finally:
            await server.close()

    try:
        asyncio.run(asyncio.wait_for(main(), 60))
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def declared(subject: ControlProtocolSubject) -> set[str]:
    """``exchange`` when the ``server`` of the plugin class has a ``hub`` parameter (the signature it declares)."""
    import inspect

    params = inspect.signature(type(subject.make()).server).parameters
    return {"exchange"} if "hub" in params else set()


def run_invariants(subject: ControlProtocolSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("control_protocol", declared(subject)))


class ControlProtocolConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ControlProtocolSubject:
        return ControlProtocolSubject(self.make_plugin, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        rows = run_invariants(self._subject(), [inv_id])
        if not rows:
            pytest.skip("not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}"
