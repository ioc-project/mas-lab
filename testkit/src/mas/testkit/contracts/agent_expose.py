#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_expose conformance kit.

An ``agent_expose`` plugin is the face an agent shows to the callers that reach it over a protocol. It publishes a
card that says who the agent is (and nothing the agent keeps private), hands each message to the agent's handler once
with the text as the caller wrote it, gives the answer back, keeps conversations apart, runs a message id once, and
answers a handler that fails or a request it cannot read with an error that holds none of the failure's text and
that does not stop it serving the next call.

The kit never opens a port: it builds the application with ``build_app(manifest, handler)`` and calls it in
process. The wire is A2A ``SendMessage`` JSON-RPC; another protocol gives the subject a ``client``: an exposure
that declares ``kit_client = "stdio"`` is called through the line protocol of the agentbridge (``StdioClient``).

Run it from the command line, ``mas-ctl verify --plugin agent_expose a2a``, or in pytest::

    class TestMyExposure(AgentExposeConformance):
        plugin_class = MyExposure
"""

from __future__ import annotations

import io
import json
import socket
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

PRIVATE = {"instructions": "PRIVATE-SYSTEM-PROMPT-TEXT", "api_key": "PRIVATE-KEY-VALUE"}


def manifest(name: str = "solo", description: str = "an agent") -> dict:
    return {
        "metadata": {"name": name, "token": PRIVATE["api_key"]},
        "spec": {"description": description, "instructions": PRIVATE["instructions"], "tools": []},
    }


@dataclass
class Handler:
    """The agent behind the exposure: echoes, raises on ``fail``, and keeps what it was called with."""

    calls: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, prompt: str, **kwargs: Any) -> dict:
        with self.lock:
            self.calls.append(
                {"prompt": prompt, "context_id": kwargs.get("context_id"), "turn_id": kwargs.get("turn_id")}
            )
        if prompt == "fail":
            raise RuntimeError("HANDLER-FAILED-WITH-DETAIL /private/path/trace.py")
        return {"text": f"echo:{prompt}", "context_id": kwargs.get("context_id")}


class A2AClient:
    """One in-process caller of an A2A application."""

    def __init__(self, app: Any) -> None:
        try:
            from fastapi.testclient import TestClient
        except ImportError as exc:
            raise RuntimeError("fastapi is not installed: the application cannot be called in process") from exc
        self._cm = TestClient(app)
        self.http = self._cm.__enter__()

    def close(self) -> None:
        self._cm.__exit__(None, None, None)

    def card(self) -> Any:
        return self.http.get("/.well-known/agent-card.json")

    def send(self, text: str, *, message_id: str | None = None, context_id: str = "ctx") -> Any:
        return self.http.post(
            "/",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "SendMessage",
                "params": {
                    "message": {
                        "role": "ROLE_USER",
                        "parts": [{"text": text}],
                        "messageId": message_id or f"m-{abs(hash(text))}-{context_id}",
                        "contextId": context_id,
                    }
                },
            },
            headers={"A2A-Version": "1.0"},
        )

    def raw(self, body: bytes, content_type: str = "application/json") -> Any:
        return self.http.post("/", content=body, headers={"A2A-Version": "1.0", "Content-Type": content_type})

    def unknown_route_refused(self) -> bool:
        """True when a request to a path the application does not serve is refused as not found."""
        return self.http.get("/no/such/path").status_code == 404

    @staticmethod
    def answer(response: Any) -> tuple[str, str]:
        """``("reply", text)`` for an answer, ``("failed", "")`` for a failed task, else ``("error", text)``."""
        try:
            body = response.json()
        except ValueError:
            return "error", response.text
        result = body.get("result") or {}
        if "message" in result:
            return "reply", "".join(p.get("text", "") for p in result["message"].get("parts", []))
        task = result.get("task") or {}
        state = str((task.get("status") or {}).get("state", ""))
        if state.endswith("COMPLETED"):
            artifacts = task.get("artifacts") or []
            text = "".join(p.get("text", "") for a in artifacts for p in a.get("parts", []))
            return "reply", text
        if "FAILED" in state or "REJECTED" in state:
            return "failed", ""
        return "error", response.text


class A2ARestClient(A2AClient):
    """One in-process caller of an A2A application on the HTTP+JSON binding (``/a2a/rest``)."""

    PATH = "/a2a/rest/message:send"

    def send(self, text: str, *, message_id: str | None = None, context_id: str = "ctx") -> Any:
        return self.http.post(
            self.PATH,
            json={
                "message": {
                    "role": "ROLE_USER",
                    "parts": [{"text": text}],
                    "messageId": message_id or f"m-{abs(hash(text))}-{context_id}",
                    "contextId": context_id,
                }
            },
            headers={"A2A-Version": "1.0"},
        )

    def raw(self, body: bytes, content_type: str = "application/json") -> Any:
        return self.http.post(self.PATH, content=body, headers={"A2A-Version": "1.0", "Content-Type": content_type})

    @staticmethod
    def answer(response: Any) -> tuple[str, str]:
        try:
            body = response.json()
        except ValueError:
            return "error", response.text
        if "message" in body:
            return "reply", "".join(p.get("text", "") for p in body["message"].get("parts", []))
        task = body.get("task") or {}
        state = str((task.get("status") or {}).get("state", ""))
        if state.endswith("COMPLETED"):
            artifacts = task.get("artifacts") or []
            return "reply", "".join(p.get("text", "") for a in artifacts for p in a.get("parts", []))
        if "FAILED" in state or "REJECTED" in state:
            return "failed", ""
        return "error", response.text


class LineReply:
    """One answer line of a line protocol, shaped like the HTTP response the other clients return."""

    def __init__(self, line: bytes) -> None:
        self.text = line.decode("utf-8", "replace")
        self.status_code = 200

    def json(self) -> Any:
        return json.loads(self.text)


class StdioClient:
    """One in-process caller of an application that speaks the line protocol of the agentbridge (``generic-stdio``).

    The application has ``serve(stdin, stdout)`` and ``card``. Each call is one request line through its real loop."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def close(self) -> None:
        pass

    def _line(self, data: bytes) -> LineReply:
        out = io.BytesIO()
        self.app.serve(io.BytesIO(data), out)
        return LineReply(out.getvalue().split(b"\n", 1)[0])

    def card(self) -> Any:
        return LineReply(json.dumps(self.app.card).encode())

    def send(self, text: str, *, message_id: str | None = None, context_id: str = "ctx") -> Any:
        request = {"cmd": "execute", "prompt": text, "context_id": context_id, "message_id": message_id}
        return self._line(json.dumps(request).encode() + b"\n")

    def raw(self, body: bytes, content_type: str = "application/json") -> Any:
        return self._line(body + b"\n")

    def unknown_route_refused(self) -> bool:
        reply = self._line(b'{"cmd": "no-such-command"}\n')
        return reply.json() == {"ok": False, "error": "unknown cmd: 'no-such-command'"}

    @staticmethod
    def answer(response: Any) -> tuple[str, str]:
        """``("reply", text)`` for an answer, else ``("error", text)``."""
        try:
            body = response.json()
        except ValueError:
            return "error", response.text
        if isinstance(body, dict) and body.get("ok") is True and isinstance(body.get("data"), str):
            return "reply", body["data"]
        return "error", response.text


WIRE_CLIENTS: dict[str, Callable[[Any], Any]] = {"jsonrpc": A2AClient, "rest": A2ARestClient}
#: The caller of an exposure by its ``kit_client`` declaration (default ``a2a``).
CLIENTS: dict[str, Callable[[Any], Any]] = {"a2a": A2AClient, "stdio": StdioClient}


@dataclass
class AgentExposeSubject:
    make: Callable[[], Any]
    name: str
    client: Callable[[Any], Any] | None = None
    wire_clients: dict[str, Callable[[Any], Any]] = field(default_factory=lambda: dict(WIRE_CLIENTS))

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = CLIENTS[getattr(self.make(), "kit_client", "a2a")]

    def app(self, handler: Handler, meta: dict | None = None) -> Any:
        return self.make().build_app(meta or manifest(), handler)

    def caller(self, handler: Handler, meta: dict | None = None) -> Any:
        return self.client(self.app(handler, meta))


def _with(s: AgentExposeSubject, body: Callable[[Handler, Any], None], meta: dict | None = None) -> None:
    handler = Handler()
    client = s.caller(handler, meta)
    try:
        body(handler, client)
    finally:
        client.close()


def _leaks(text: str) -> list[str]:
    return [v for v in (*PRIVATE.values(), "HANDLER-FAILED", "private/path", "Traceback") if v in text]


@invariant("AE-01", "It publishes a card that names the agent and holds nothing the agent keeps private.")
def _card(s: AgentExposeSubject) -> None:
    for name, description in (("solo", "an agent"), ("agent-é 日本", "line one\nline two"), ("x" * 120, "")):

        def body(handler: Handler, client: Any, name: str = name) -> None:
            res = client.card()
            assert res.status_code == 200, f"the card of {name[:20]!r} answered {res.status_code}"
            card = res.json()
            assert card.get("name") == name, f"the card names {card.get('name')!r}, not {name!r}"
            assert not _leaks(res.text), f"the card holds {_leaks(res.text)}"
            assert not handler.calls, "reading the card ran the agent"

        _with(s, body, manifest(name, description))


@invariant("AE-02", "A message reaches the agent once, with its text as written, and the agent's answer comes back.")
def _round_trip(s: AgentExposeSubject) -> None:
    texts = [
        "hello",
        "  Padded UPPER Text  ",
        "héllo wörld 日本語 \U0001f600",
        "line1\nline2\r\n\ttab",
        "x" * 20_000,
        '{"json": [1, 2]}',
        "<b>&amp;</b>",
    ]

    def body(handler: Handler, client: Any) -> None:
        for i, text in enumerate(texts):
            kind, got = client.answer(client.send(text, message_id=f"m{i}", context_id=f"c{i}"))
            assert kind == "reply", f"{text[:20]!r}: the answer was a {kind}"
            assert got == f"echo:{text}", f"{text[:20]!r}: the reply came back as {got[:60]!r}"
        assert [c["prompt"] for c in handler.calls] == texts, "the agent did not get each text once, as written"

    _with(s, body)


@invariant(
    "AE-03", "A message id run again in the same conversation is not run again: the caller gets the first answer."
)
def _message_id_once(s: AgentExposeSubject) -> None:
    def body(handler: Handler, client: Any) -> None:
        first = client.answer(client.send("one", message_id="dup", context_id="c1"))
        again = client.answer(client.send("two", message_id="dup", context_id="c1"))
        assert first == again == ("reply", "echo:one"), f"a resent id was answered {again}, the first {first}"
        assert [c["prompt"] for c in handler.calls] == ["one"], "a resent message id ran the agent again"
        new = client.answer(client.send("three", message_id="fresh", context_id="c1"))
        assert new == ("reply", "echo:three"), "a new message id was taken for a resend"
        other = client.answer(client.send("four", message_id="dup", context_id="c2"))
        assert other == ("reply", "echo:four"), "an id used in another conversation was taken for a resend"

    _with(s, body)


@invariant(
    "AE-04",
    "Conversations are apart: the agent is told the caller's conversation, and an id made to look internal is refused.",
)
def _conversations(s: AgentExposeSubject) -> None:
    def body(handler: Handler, client: Any) -> None:
        for ctx in ("alpha", "beta", "é-3"):
            client.send(f"in {ctx}", message_id=f"id-{ctx}", context_id=ctx)
        told = {c["prompt"]: c["context_id"] for c in handler.calls}
        assert told == {"in alpha": "alpha", "in beta": "beta", "in é-3": "é-3"}, f"the agent was told {told}"
        before = len(handler.calls)
        kind, _ = client.answer(client.send("sneak", message_id="sn", context_id="own.someone-else"))
        assert kind != "reply", "a conversation id made to look like a caller's own was answered"
        assert len(handler.calls) == before, "the agent ran for a conversation id made to look internal"

    _with(s, body)


@invariant(
    "AE-05", "An agent that fails gives the caller a failure with none of its detail, and the next message is served."
)
def _failure(s: AgentExposeSubject) -> None:
    def body(handler: Handler, client: Any) -> None:
        res = client.send("fail", message_id="f1")
        kind, text = client.answer(res)
        assert kind != "reply", f"a failed agent was answered as a reply {text!r}"
        assert res.status_code < 500 or kind != "reply", "the failure came back as a server crash"
        assert not _leaks(res.text), f"the failure shows the caller {_leaks(res.text)}"
        assert client.answer(client.send("after", message_id="f2")) == ("reply", "echo:after"), (
            "the exposure did not serve the message after a failure"
        )

    _with(s, body)


@invariant("AE-06", "A request it cannot read is refused without running the agent or crashing, and it keeps serving.")
def _hostile(s: AgentExposeSubject) -> None:
    junk = [
        (b"{not json", "application/json"),
        (b"", "application/json"),
        (b"[]", "application/json"),
        (b'{"jsonrpc":"2.0","id":1,"method":"NoSuchMethod"}', "application/json"),
        (b'{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{}}', "application/json"),
        (
            b'{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{"message":{"parts":[{"text":5}]}}}',
            "application/json",
        ),
        (b"\xff\xfe\x00", "application/json"),
        (b"x" * 2_000_000, "application/json"),
        (b"plain text", "text/plain"),
    ]

    def body(handler: Handler, client: Any) -> None:
        for raw, ctype in junk:
            res = client.raw(raw, ctype)
            assert res.status_code < 500, f"{raw[:20]!r} crashed it with {res.status_code}"
            assert not _leaks(res.text), f"{raw[:20]!r} was answered with {_leaks(res.text)}"
        assert client.unknown_route_refused(), "an unknown path was not refused as not found"
        assert not handler.calls, "an unreadable request ran the agent"
        assert client.answer(client.send("ok", message_id="ok1")) == ("reply", "echo:ok"), (
            "it stopped serving after junk"
        )

    _with(s, body)


@invariant("AE-07", "Building opens no listener, and two applications from one exposure share no state.")
def _independent(s: AgentExposeSubject) -> None:
    opened: list[str] = []
    real_bind, real_listen = socket.socket.bind, socket.socket.listen

    def bind(self: socket.socket, *a: Any, **kw: Any) -> Any:
        opened.append("bind")
        return real_bind(self, *a, **kw)

    def listen(self: socket.socket, *a: Any, **kw: Any) -> Any:
        opened.append("listen")
        return real_listen(self, *a, **kw)

    socket.socket.bind, socket.socket.listen = bind, listen  # type: ignore[method-assign]
    try:
        exposure = s.make()
        h1, h2 = Handler(), Handler()
        app1, app2 = exposure.build_app(manifest(), h1), exposure.build_app(manifest(), h2)
    finally:
        socket.socket.bind, socket.socket.listen = real_bind, real_listen  # type: ignore[method-assign]
    assert not opened, f"building the application opened a listener ({opened})"
    c1, c2 = s.client(app1), s.client(app2)
    try:
        assert c1.answer(c1.send("a", message_id="same", context_id="c")) == ("reply", "echo:a")
        assert c2.answer(c2.send("b", message_id="same", context_id="c")) == ("reply", "echo:b"), (
            "a message id used on one application suppressed it on another"
        )
        assert [c["prompt"] for c in h1.calls] == ["a"] and [c["prompt"] for c in h2.calls] == ["b"], (
            "one application's messages reached the other's agent"
        )
    finally:
        c1.close()
        c2.close()


@invariant("AE-08", "Callers at once never swap answers: each of many concurrent messages gets its own.")
def _concurrent(s: AgentExposeSubject) -> None:
    def body(handler: Handler, client: Any) -> None:
        def one(i: int) -> tuple[str, str]:
            return client.answer(client.send(f"q{i}", message_id=f"cm-{i}", context_id=f"cc-{i % 5}"))

        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(one, range(40)))
        assert got == [("reply", f"echo:q{i}") for i in range(40)], f"concurrent answers: {got[:3]}..."
        assert sorted(c["prompt"] for c in handler.calls) == sorted(f"q{i}" for i in range(40)), (
            "the agent did not run each message exactly once"
        )

    _with(s, body)


@invariant(
    "AE-09",
    "A setting the exposure declares as bad (`bad_settings`: constructor arguments) is refused with ValueError, at "
    "construction or at building the application, and nothing listens; the settings it declares good "
    "(`good_settings`) are accepted.",
)
def _bad_endpoint(s: AgentExposeSubject) -> None:
    probe = s.make()
    bad = list(probe.bad_settings)
    cls = type(probe)
    opened: list[str] = []
    real_bind, real_listen = socket.socket.bind, socket.socket.listen

    def bind(self: socket.socket, *a: Any, **kw: Any) -> Any:
        opened.append("bind")
        return real_bind(self, *a, **kw)

    def listen(self: socket.socket, *a: Any, **kw: Any) -> Any:
        opened.append("listen")
        return real_listen(self, *a, **kw)

    socket.socket.bind, socket.socket.listen = bind, listen  # type: ignore[method-assign]
    try:
        for kwargs in bad:
            try:
                cls(**kwargs).build_app(manifest(), Handler())
            except ValueError:
                continue
            except Exception as exc:
                raise AssertionError(f"the bad setting {kwargs} raised {type(exc).__name__}, not ValueError") from exc
            raise AssertionError(f"the bad setting {kwargs} was accepted")
        for kwargs in getattr(probe, "good_settings", ()) or ():
            try:
                cls(**kwargs).build_app(manifest(), Handler())
            except Exception as exc:
                raise AssertionError(f"the good setting {kwargs} was refused: {type(exc).__name__}: {exc}") from exc
    finally:
        socket.socket.bind, socket.socket.listen = real_bind, real_listen  # type: ignore[method-assign]
    assert not opened, f"refusing or building with these settings opened a listener ({opened})"


@invariant(
    "AE-10",
    "Every other wire the exposure declares (`wires`) carries the same contract: a message reaches the agent once "
    "with its text and conversation, a repeated message id runs once, a failing agent gives a failure with none "
    "of its detail, an unreadable request is refused without running the agent, and the next call is served.",
)
def _other_wires(s: AgentExposeSubject) -> None:
    wires = _other_wire_names(s.make())
    unknown = [w for w in wires if w not in s.wire_clients]
    assert not unknown, f"the exposure declares the wires {unknown} and the kit has no client to speak them"
    for wire in wires:
        factory = s.wire_clients[wire]
        handler = Handler()
        client = factory(s.app(handler))
        try:
            for text in ("hello", "é密🔑 \n  Spaced  ", "x" * 3000):
                before = len(handler.calls)
                got = client.answer(client.send(text, message_id=f"id-{len(text)}", context_id="conv-1"))
                assert got == ("reply", f"echo:{text}"), f"{wire}: {text[:20]!r} came back as {got[0]} {got[1][:40]!r}"
                assert len(handler.calls) == before + 1, (
                    f"{wire}: a message ran the agent {len(handler.calls) - before} times"
                )
                assert handler.calls[-1]["prompt"] == text and handler.calls[-1]["context_id"] == "conv-1", (
                    f"{wire}: the agent was told {handler.calls[-1]}"
                )
            runs = len(handler.calls)
            first = client.answer(client.send("again", message_id="same", context_id="conv-1"))
            second = client.answer(client.send("again", message_id="same", context_id="conv-1"))
            assert first == second and len(handler.calls) == runs + 1, (
                f"{wire}: a repeated message id ran the agent again"
            )
            other = client.answer(client.send("again", message_id="same", context_id="conv-2"))
            assert other == ("reply", "echo:again") and len(handler.calls) == runs + 2, (
                f"{wire}: a message id of one conversation suppressed the same id in another"
            )
            failed = client.send("fail", message_id="boom", context_id="conv-1")
            assert client.answer(failed)[0] in ("failed", "error"), f"{wire}: a failing agent gave an answer"
            assert not _leaks(failed.text), (
                f"{wire}: a failing agent's detail reached the caller: {_leaks(failed.text)}"
            )
            runs = len(handler.calls)
            for body in (b"not json", b"[1, 2", b'{"message": 5}', b"\xff\xfe", b"{" * 5000):
                bad = client.raw(body)
                assert bad.status_code < 500 or client.answer(bad)[0] != "reply", (
                    f"{wire}: junk {body[:10]!r} crashed it"
                )
                assert client.answer(bad)[0] != "reply", f"{wire}: junk {body[:10]!r} got an answer"
                assert not _leaks(bad.text), f"{wire}: a refusal shows {_leaks(bad.text)}"
            assert len(handler.calls) == runs, f"{wire}: an unreadable request ran the agent"
            assert client.answer(client.send("after", message_id="m-after", context_id="conv-1")) == (
                "reply",
                "echo:after",
            ), f"{wire}: the next call after junk and a failure is not served"
        finally:
            client.close()


def _other_wire_names(plugin: Any) -> list[str]:
    return [w for w in (getattr(plugin, "wires", ()) or ()) if w != "jsonrpc"]


def declared(subject: AgentExposeSubject) -> set[str]:
    """``bad_settings`` when the exposure lists settings it refuses, ``wires`` when it lists a wire besides JSON-RPC:
    what its class declares (``bad_settings``, ``wires``)."""
    plugin = subject.make()
    found: set[str] = set()
    if getattr(plugin, "bad_settings", ()):
        found.add("bad_settings")
    if _other_wire_names(plugin):
        found.add("wires")
    return found


def run_invariants(subject: AgentExposeSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("agent_expose", declared(subject)))


class AgentExposeConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> AgentExposeSubject:
        return AgentExposeSubject(self.make_plugin, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        rows = run_invariants(self._subject(), [inv_id])
        if not rows:
            pytest.skip("not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}"
