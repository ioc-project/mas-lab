#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_comm conformance kit, and the shared ``check_agent_comm`` helper.

An agent_comm link carries one agent's message to a peer and brings the answer back. The kernel relies on it to put
the message at the named peer and nowhere else, to say who sent it from what the link knows (never from what the
caller wrote), to raise (never return) when the peer fails or does not exist, to carry only the headers meant to
travel, and to keep one send's answer from reaching another send.

The kit asks it over a mesh of three endpoints ``a``, ``b`` and ``c``. How a mesh is built depends on the link (a
fabric, a run-turn function, a stack of layers): ``AgentCommSubject.mesh`` builds it from the recording ``Peers``
that answer for the agents; with none given, the mesh of a library link is chosen by its plugin name, and any other
link is reported as not checked.

Run it from the command line, ``mas-ctl verify --plugin agent_comm local``, or in pytest::

    class TestMyLink(AgentCommConformance):
        mesh = staticmethod(my_mesh)
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from mas.library.standard.lib.comm.capabilities import CAPABILITY_FLAGS, read_capabilities
from mas.library.standard.lib.comm.delegation_api import link_uses
from mas.library.standard.lib.comm.headers import bound_headers, get_headers
from mas.runtime.contracts.agent_comm import (
    AgentCommError,
    SendContext,
    bound_context,
    bound_session,
    current_context,
    inbound_send,
)
from mas.runtime.contracts.control import SessionPaused
from mas.testkit.contracts.base import Conformance, Kit, make_registry, probe_undeclared

OnRequestSetter = Callable[[int, Callable[..., str]], None]


async def check_agent_comm(
    endpoints: Sequence[Any],
    *,
    on_request: OnRequestSetter | None = None,
    ping: str = "ping",
    ack_prefix: str = "ack:",
) -> None:
    """Run send, header, and capability checks. Reply is ``ack_prefix + ping``."""
    if len(endpoints) < 3:
        raise ValueError("check_agent_comm needs at least three endpoints")
    a, b, c = endpoints[0], endpoints[1], endpoints[2]
    if a is b or b is c or a is c:
        raise AssertionError("check_agent_comm needs three distinct endpoints")
    await _assert_unicast(a, b, ping=ping, expected=f"{ack_prefix}{ping}")
    if on_request is not None:
        await _assert_unicast_headers(a, b, on_request, ack_prefix=ack_prefix)
    caps = a.capabilities()
    missing = [flag for flag in CAPABILITY_FLAGS if flag not in caps]
    if missing:
        raise AssertionError(f"capabilities() omitted {missing}")
    for flag, value in caps.items():
        if flag in CAPABILITY_FLAGS and type(value) is not bool:
            raise AssertionError(f"capability {flag!r} is not a bool")


async def _assert_unicast(a: Any, b: Any, *, ping: str, expected: str) -> None:
    reply = await a.asend(str(b.agent_id), ping)
    if reply != expected:
        raise AssertionError(f"unicast reply {reply!r}")
    try:
        await a.asend("missing-peer", "x")
    except AgentCommError:
        return
    raise AssertionError("unicast to a missing peer must raise AgentCommError")


def _assert_subset(expected: dict[str, str], seen: dict[str, str], where: str) -> None:
    missing = {k: v for k, v in expected.items() if seen.get(k) != v}
    if missing:
        raise AssertionError(f"{where}: headers {missing!r} did not arrive (saw {seen!r})")


async def _assert_unicast_headers(
    a: Any,
    b: Any,
    on_request: OnRequestSetter,
    *,
    ack_prefix: str,
) -> None:
    seen: list[dict[str, str]] = []

    def _handler(task: str, **_kw: Any) -> str:
        seen.append(get_headers())
        return f"{ack_prefix}{task}"

    on_request(1, _handler)
    explicit = {"x-check": "explicit"}
    if await a.asend(str(b.agent_id), "h1", headers=explicit) != f"{ack_prefix}h1":
        raise AssertionError("unicast with headers changed the reply")
    _assert_subset(explicit, seen[-1], "unicast explicit")
    hop = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    with bound_headers({"x-ambient": "ambient", "x-check": "ambient", "traceparent": hop}):
        await a.asend(str(b.agent_id), "h2", headers=explicit)
        arrived = seen[-1]
        _assert_subset({"x-check": "explicit"}, arrived, "unicast merge explicit wins")
        if arrived.get("x-ambient") == "ambient":
            raise AssertionError("a non-hop ambient header rode the send")
        if "traceparent" not in arrived:
            raise AssertionError("hop-safe ambient traceparent did not ride the send")
        if get_headers().get("x-check") != "ambient":
            raise AssertionError("receiver headers leaked into the sender context")
    if "x-ambient" in get_headers():
        raise AssertionError("ambient headers leaked out of their block")


# ---------------------------------------------------------------------------------------------------------------
# The kit
# ---------------------------------------------------------------------------------------------------------------

INVARIANTS, invariant = make_registry()

NAMES = ("a", "b", "c")


@dataclass
class Peers:
    """The agents behind a mesh: they answer ``ack:<agent>:<task>`` and keep what they saw.

    A task ``fail`` makes the agent raise, a task that starts with ``hang`` makes it stay silent until ``release()``;
    anything else is answered. ``log`` holds, per received message, the agent,
    the task, the ambient headers and the sender and intent the link said.
    """

    log: list[dict] = field(default_factory=list)
    on_request: Callable[[str, str], None] | None = None
    _gate: asyncio.Event | None = None

    async def serve(self, agent_id: str, task: str) -> str:
        inbound = inbound_send()
        self.log.append(
            {
                "agent": agent_id,
                "task": task,
                "headers": dict(get_headers()),
                "sender": inbound.sender if inbound else None,
                "intent": inbound.intent if inbound else None,
                "context": current_context(),
            }
        )
        if self.on_request is not None:
            self.on_request(agent_id, task)
        if task == "fail":
            raise RuntimeError("PEER-FAILED")
        if task.startswith("hang"):
            if self._gate is None:
                self._gate = asyncio.Event()
            await self._gate.wait()
        await asyncio.sleep(0)
        return f"ack:{agent_id}:{task}"

    def release(self) -> None:
        """Let the silent peers answer, late."""
        if self._gate is None:
            self._gate = asyncio.Event()
        self._gate.set()

    def received(self, agent: str) -> list[dict]:
        return [m for m in self.log if m["agent"] == agent]


Mesh = Callable[[Peers], Sequence[Any]]


def _local_mesh(peers: Peers) -> list[Any]:
    from mas.library.standard.plugins.agentcomm.local import LocalAgentComm

    async def run_turn(agent_id: str, task: str, *_rest: Any) -> str:
        if agent_id not in NAMES:
            raise AgentCommError(f"no agent {agent_id!r}")
        return await peers.serve(agent_id, task)

    return [LocalAgentComm(run_turn, agent_id=n) for n in NAMES]


def _group_mesh(peers: Peers) -> list[Any]:
    from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric

    fabric = LocalGroupFabric()

    def handler(name: str) -> Callable[..., Any]:
        async def serve(task: str, **kw: Any) -> str:
            with bound_context(str(kw.get("context_id") or "")):
                return await peers.serve(name, task)

        return serve

    return [
        LocalGroupAgentComm(name=f"acme/lab/mas/{n}", fabric=fabric, on_request=handler(n), reply_timeout_s=5.0)
        for n in NAMES
    ]


def _stack_mesh(peers: Peers, *above: Callable[[], Any]) -> list[Any]:
    from mas.library.standard.plugins.agentcomm.stack import StackAgentComm

    return [StackAgentComm(layers=[link, *(layer() for layer in above)]) for link in _local_mesh(peers)]


MESHES: dict[str, Mesh] = {
    "local": _local_mesh,
    "local_group": _group_mesh,
    "stack": _stack_mesh,
}


@dataclass
class Remote:
    """A link joined to a fake peer that answers over a real loopback socket: ``link`` reaches ``target``.

    ``kill()`` shuts the peer down for good (the port stays closed); ``close()`` releases everything.
    """

    link: Any
    target: str
    kill: Callable[[], None]
    close: Callable[[], None]


# How a link over a network is joined to a fake peer: given ``handler(task) -> reply`` (a plain function run in the
# peer's own threads; it may raise or block) and the longest the link may wait for the peer, it gives a ``Remote``.
RemoteBuilder = Callable[[Callable[[str], str], float], Remote]


def _answer(handler: Callable[[str], str], prompt: str, context: str) -> dict[str, Any]:
    with bound_context(context):
        return {"artifacts": [{"text": handler(prompt)}], "text": ""}


def _serve_a2a(name: str, handler: Callable[[str], str]) -> tuple[int, Any]:
    """An A2A server of the lab, named ``name``, on a free loopback port: its port and its handle."""
    import socket
    import time

    try:
        from library_ioa.plugins.a2a.exposure import A2AExposure
        from library_ioa.plugins.webserver import UvicornWebServer
    except ImportError as exc:  # pragma: no cover  (the a2a package is not installed)
        raise RuntimeError(f"the a2a link is not installed: {exc}") from exc
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])

    def inbound(proceed: Any) -> Any:
        async def chain(envelope: Any) -> Any:
            # the headers the caller sent over the wire are the ambient headers of the peer's turn
            with bound_headers(dict(envelope.headers)):
                return await proceed(envelope)

        return chain

    exposure = A2AExposure(
        endpoint={"protocol": "a2a", "usage": ["connect", "listen"], "url": f"http://127.0.0.1:{port}"},
        webserver=UvicornWebServer(),
        inbound=inbound,
    )
    handle = exposure.serve_background(
        {"metadata": {"name": name}, "spec": {"description": "a fake peer"}},
        lambda prompt, **kw: _answer(handler, prompt, str(kw.get("context_id") or "")),
    )
    deadline = time.monotonic() + 5
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return port, handle
        except OSError:
            if time.monotonic() > deadline:
                handle.close()
                raise AssertionError(f"the fake a2a peer never listened on {port}") from None
            time.sleep(0.05)


def _a2a_remote(handler: Callable[[str], str], timeout: float) -> Remote:
    """The a2a link and the A2A server of the lab on a free loopback port: no network beyond this machine."""
    from library_ioa.plugins.a2a.agent_comm import A2AAgentComm

    port, handle = _serve_a2a("worker", handler)
    link = A2AAgentComm(f"http://127.0.0.1:{port}", timeout=timeout)

    def close() -> None:
        link.stop()
        handle.close()

    return Remote(link, "worker", handle.close, close)


class _A2AEndpoint:
    """One endpoint of the a2a mesh: it speaks for ``agent_id`` and reaches each peer by that peer's own A2A url.

    An a2a link reaches one agent at its url; the endpoint holds one such link per peer and picks it by the
    target name. Everything else (identity, headers, intents, ids) is the a2a link's own.
    """

    def __init__(self, agent_id: str, urls: dict[str, str], host: _A2AMeshHost) -> None:
        self.agent_id = agent_id
        self._urls = urls
        self._host = host
        self._links: dict[str, Any] = {}
        self._stopped = False

    def uses(self) -> frozenset[str]:
        """What an a2a link declares of the delegation APIs, and nothing more."""
        from library_ioa.plugins.a2a.agent_comm import A2AAgentComm

        return frozenset(A2AAgentComm.USES)

    def capabilities(self) -> dict[str, bool]:
        """What an a2a link declares, and nothing more."""
        from library_ioa.plugins.a2a.agent_comm import A2AAgentComm

        return dict(A2AAgentComm.CAPABILITIES)

    def start(self) -> None:
        self._stopped = False

    def _link(self, target: str) -> Any:
        from library_ioa.plugins.a2a.agent_comm import A2AAgentComm

        if target not in self._urls:
            raise AgentCommError(f"no agent {target!r}")
        if target not in self._links:
            link = A2AAgentComm(self._urls[target])
            link.agent_id = self.agent_id
            self._links[target] = link
        return self._links[target]

    async def asend(self, target_agent_id: str, task: str, **kwargs: Any) -> str:
        return await self._link(str(target_agent_id)).asend(str(target_agent_id), task, **kwargs)

    async def alist_agents(self) -> list[str]:
        """The agents of the peers' cards: one a2a link per peer, each asked for its card's name."""
        names: list[str] = []
        for target in self._urls:
            if target != self.agent_id:
                names.extend(await self._link(target).alist_agents())
        return list(dict.fromkeys(names))

    async def probe(self) -> Any:
        """Up when every peer's card answers; the first one that does not is the answer."""
        from mas.runtime.reliability.provider_caps import Probe

        for target in self._urls:
            if target != self.agent_id and not (got := await self._link(target).probe()).ok:
                return got
        return Probe(ok=True)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        for link in self._links.values():
            link.stop()
        self._links.clear()
        self._host.release(self)


class _A2AMeshHost:
    """The three A2A servers of a mesh, the thread that runs the peers for them, and who still uses them."""

    def __init__(self, peers: Peers) -> None:
        import threading

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="a2a-mesh-peers", daemon=True)
        self._thread.start()
        original_release = peers.release
        # the silent peers wait on the peers' loop: they are let go from there
        peers.release = lambda: self._loop.call_soon_threadsafe(original_release)  # type: ignore[method-assign]
        self._handles: list[Any] = []
        self.urls: dict[str, str] = {}
        self.endpoints: list[_A2AEndpoint] = []
        try:
            for name in NAMES:
                port, handle = _serve_a2a(name, lambda task, name=name: self._serve(peers, name, task))
                self._handles.append(handle)
                self.urls[name] = f"http://127.0.0.1:{port}"
        except BaseException:
            self._close()
            raise
        self.endpoints = [_A2AEndpoint(name, self.urls, self) for name in NAMES]

    def _serve(self, peers: Peers, name: str, task: str) -> str:
        arrived = dict(get_headers())  # what came over the wire, bound by the server for this turn
        context = current_context()  # the contextId the caller sent, bound by the server for this turn

        async def serve() -> str:
            with bound_headers(arrived), bound_context(context):
                return await peers.serve(name, task)

        return asyncio.run_coroutine_threadsafe(serve(), self._loop).result()

    def release(self, endpoint: _A2AEndpoint) -> None:
        if all(e._stopped for e in self.endpoints):
            self._close()

    def _close(self) -> None:
        for handle in self._handles:
            try:
                handle.close()
            except Exception:  # noqa: BLE001  (a server that is already down)
                pass
        self._handles.clear()
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)
        if not self._loop.is_running():
            self._loop.close()


def _a2a_mesh(peers: Peers) -> list[Any]:
    """Three A2A servers on loopback, one per agent, and an a2a link from each agent to each of the others."""
    return list(_A2AMeshHost(peers).endpoints)


MESHES["a2a"] = _a2a_mesh

REMOTES: dict[str, RemoteBuilder] = {"a2a": _a2a_remote}


def _declares_in_process(links: Sequence[Any]) -> bool:
    """Whether every link DECLARES (``IN_PROCESS = True``) that it carries a message inside this process: no socket, no
    peer on another host, so what a remote peer is asked (AC-16, AC-17) is not in its contract. A stack declares what
    its bottom link declares: a stack over a2a is not in-process."""
    return bool(links) and all(getattr(link, "IN_PROCESS", False) is True for link in links)


@dataclass
class AgentCommSubject:
    make: Callable[[], Any]
    name: str
    mesh: Mesh | None = None
    remote: RemoteBuilder | None = None

    @property
    def has_mesh(self) -> bool:
        return (self.mesh or MESHES.get(self.name)) is not None

    def build(self) -> tuple[Peers, list[Any]]:
        """A fresh mesh of three endpoints over fresh peers."""
        mesh = self.mesh or MESHES.get(self.name)
        assert mesh is not None, (
            f"the subject {self.name!r} gives no way to build a mesh of three links over the kit's peers: "
            "give AgentCommSubject a mesh (Peers in, three links out) or register one in MESHES"
        )
        peers = Peers()
        links = list(mesh(peers))
        assert len(links) >= 3, "a mesh has three endpoints"
        return peers, links


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _short(link: Any) -> str:
    return str(link.agent_id).rsplit("/", 1)[-1]


def _stop(links: Sequence[Any]) -> None:
    for link in links:
        for name in ("stop", "close"):
            fn = getattr(link, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001  (AC-10 reports a link that cannot stop)
                    pass


def _with_mesh(s: AgentCommSubject, body: Callable[[Peers, list[Any]], Any]) -> None:
    peers, links = s.build()
    for link in links:
        start = getattr(link, "start", None)
        if callable(start):
            start()
    try:
        _run(body(peers, links))
    finally:
        _stop(links)


@invariant("AC-01", "A send is answered by its target and reaches it alone: each peer gets its own messages only.")
def _to_the_target(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a, b, c = links[:3]
        for src, dst in ((a, b), (a, c), (c, b), (b, a), (c, a)):
            task = f"{_short(src)}->{_short(dst)}"
            got = await src.asend(_short(dst), task)
            assert got == f"ack:{_short(dst)}:{task}", f"the reply to {task!r} was {got!r}"
        for agent, tasks in (("a", ["b->a", "c->a"]), ("b", ["a->b", "c->b"]), ("c", ["a->c"])):
            assert [m["task"] for m in peers.received(agent)] == tasks, (
                f"{agent} received {[m['task'] for m in peers.received(agent)]}, not {tasks}"
            )

    _with_mesh(s, body)


@invariant("AC-02", "A target that does not exist raises AgentCommError; the link still works afterwards.")
def _unknown_target(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        for target in ("missing-peer", "", "b/../x", "é" * 50):
            try:
                got = await links[0].asend(target, "x")
            except AgentCommError:
                pass
            except Exception as exc:
                raise AssertionError(
                    f"target {target!r} raised {type(exc).__name__}, not AgentCommError: {exc}"
                ) from exc
            else:
                raise AssertionError(f"target {target!r} was answered with {got!r}")
        assert await links[0].asend("b", "still") == "ack:b:still", "the link broke after an unknown target"

    _with_mesh(s, body)


@invariant("AC-03", "A peer that fails makes the send raise: its failure is never returned as the reply text.")
def _failed_peer(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        try:
            got = await links[0].asend("b", "fail")
        except Exception:  # noqa: BLE001  (any error: the contract asks that it raises)
            pass
        else:
            raise AssertionError(f"a peer that failed gave the reply {got!r}")
        assert await links[0].asend("b", "next") == "ack:b:next", "a peer's failure broke the next send"

    _with_mesh(s, body)


@invariant("AC-04", "Who the receiver sees as the sender is the link's own identity, whatever the caller writes.")
def _sender_is_the_link(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        for context in (None, SendContext(sender="evil"), SendContext(sender="c", headers={"x-sender": "c"})):
            before = len(peers.log)
            await a.asend("b", "who", context=context)
            seen = peers.log[before]["sender"]
            assert seen == str(a.agent_id), f"context {context!r}: the receiver saw sender {seen!r}, not {a.agent_id!r}"

    _with_mesh(s, body)


@invariant(
    "AC-05", "The text arrives and returns intact: empty, newlines, non-ASCII, and as large as one message may be."
)
def _text_intact(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        for task in (
            "",
            "x",
            "line1\nline2\r\n\ttab",
            "héllo wörld 日本語 \U0001f600",
            "a" * 100_000,
            '{"json": [1, 2]}',
        ):
            got = await links[0].asend("c", task)
            assert got == f"ack:c:{task}", f"a task of {len(task)} characters came back as {got[:60]!r}"
            assert peers.received("c")[-1]["task"] == task, f"a task of {len(task)} characters arrived changed"

    _with_mesh(s, body)


@invariant(
    "AC-06",
    "Answers go to their sends: many sends at once from three senders never swap replies, and a sender's order holds.",
)
def _no_crosstalk(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        jobs = [(i % 3, (i + 1) % 3 if i % 2 else (i + 2) % 3, f"job-{i}") for i in range(30)]
        replies = await asyncio.gather(*(links[src].asend(NAMES[dst], task) for src, dst, task in jobs))
        for (_src, dst, task), got in zip(jobs, replies, strict=True):
            assert got == f"ack:{NAMES[dst]}:{task}", f"{task} was answered with {got!r}"
        before = len(peers.log)
        for i in range(10):
            await links[0].asend("b", f"seq-{i}")
        order = [m["task"] for m in peers.log[before:] if m["agent"] == "b"]
        assert order == [f"seq-{i}" for i in range(10)], f"one sender's messages arrived as {order}"

    _with_mesh(s, body)


@invariant(
    "AC-07", "Only the headers meant to travel do: explicit headers win, hop headers ride, others stay on their hop."
)
def _headers(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        explicit = {"x-check": "explicit"}
        before = len(peers.log)
        assert await a.asend("b", "h1", headers=explicit) == "ack:b:h1"
        got = peers.log[before]["headers"]
        assert got.get("x-check") == "explicit", f"explicit headers did not arrive: {got}"
        hop = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        with bound_headers({"x-ambient": "ambient", "x-check": "ambient", "traceparent": hop}):
            await a.asend("b", "h2", headers=explicit)
            arrived = peers.log[-1]["headers"]
            assert arrived.get("x-check") == "explicit", f"on a merge the explicit header lost: {arrived}"
            assert "x-ambient" not in arrived, "a header that is not meant to travel rode the send"
            assert "traceparent" in arrived, "the trace header did not ride the send"
            assert get_headers().get("x-check") == "ambient", "the receiver's headers leaked into the sender"
        assert "x-ambient" not in get_headers(), "the sender's ambient headers outlived their block"

    _with_mesh(s, body)


@invariant("AC-08", "It does not edit what the caller passes: the headers and the context are as they were.")
def _inputs_untouched(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        headers = {"x-a": "1", "traceparent": "00-" + "c" * 32 + "-" + "d" * 16 + "-01"}
        context = SendContext(headers={"x-b": "2"}, sender="c", fields={"k": "v"})
        h0, c0 = copy.deepcopy(headers), copy.deepcopy(context)
        await links[0].asend("b", "t", headers=headers, context=context)
        assert headers == h0, f"the caller's headers became {headers}"
        assert context == c0, f"the caller's context became {context}"

    _with_mesh(s, body)


@invariant("AC-09", "An intent it does not know is refused with AgentCommError; the plain task is always honoured.")
def _intents(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        assert await a.asend("b", "t", context=SendContext(intent="task")) == "ack:b:t", (
            "the plain task was not honoured"
        )
        for intent in ("not-an-intent", "TASK\x00", "x" * 300):
            try:
                got = await a.asend("b", "t", context=SendContext(intent=intent))
            except AgentCommError:
                continue
            except Exception as exc:
                raise AssertionError(f"intent {intent[:20]!r} raised {type(exc).__name__}, not AgentCommError") from exc
            raise AssertionError(f"intent {intent[:20]!r} was answered with {got!r}")

    _with_mesh(s, body)


@invariant(
    "AC-10",
    "It declares what it can do: every capability flag is there and a bool, and start and stop can be repeated.",
)
def _capabilities_and_lifecycle(s: AgentCommSubject) -> None:
    peers, links = s.build()
    for link in links:
        caps = read_capabilities(link)
        assert caps is not None, "it declares no capabilities: no capabilities() and no CAPABILITIES"
        missing = [f for f in CAPABILITY_FLAGS if f not in caps]
        assert not missing, f"capabilities() omitted {missing}"
        bad = [f for f in CAPABILITY_FLAGS if type(caps[f]) is not bool]
        assert not bad, f"capabilities {bad} are not bool"
        assert caps["unicast"] is True, "a link that cannot send to one peer is not a link"
    for link in links:
        for name in ("start", "start", "stop", "stop"):
            fn = getattr(link, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception as exc:
                    raise AssertionError(f"{name}() twice: {type(exc).__name__}: {exc}") from exc


@invariant("AC-11", "It is a function of its sends: a mesh that has served other sends answers as a fresh one.")
def _no_hidden_state(s: AgentCommSubject) -> None:
    script = [("a", "b", "one"), ("b", "c", "two"), ("c", "a", "three"), ("a", "c", "é"), ("b", "a", "")]

    async def play(links: list[Any]) -> list[str]:
        by = dict(zip(NAMES, links, strict=False))
        return [await by[src].asend(dst, task) for src, dst, task in script]

    async def body(peers: Peers, links: list[Any]) -> None:
        first = await play(links)
        second = await play(links)
        assert first == second, f"the same sends were answered {first} and then {second}"
        peers2, links2 = s.build()
        try:
            for link in links2:
                getattr(link, "start", lambda: None)()
            assert await play(links2) == first, "a fresh mesh answers differently from a used one"
        finally:
            _stop(links2)

    _with_mesh(s, body)


@invariant(
    "AC-12",
    "A message id is delivered once: a resend with the same id is not delivered again and gets the first answer.",
)
def _message_id_once(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        for i, mid in enumerate(("m-1", "id-é", "x" * 64)):
            ctx = SendContext(message_id=mid)
            first = await a.asend("b", f"first-{i}", context=ctx, context_id=f"conversation-{i}")
            again = await a.asend("b", f"second-{i}", context=ctx, context_id=f"conversation-{i}")
            assert again == first, f"id {mid[:10]!r}: the resend was answered {again!r}, the first was {first!r}"
            delivered = [m["task"] for m in peers.received("b") if m["task"].endswith(f"-{i}")]
            assert delivered == [f"first-{i}"], f"id {mid[:10]!r} was delivered {delivered}"
        other = await a.asend("b", "fresh", context=SendContext(message_id="another"))
        assert other == "ack:b:fresh", "a new id was taken for a resend"

    _with_mesh(s, body)


@invariant(
    "AC-13",
    "A peer that stays silent never produces a wrong reply: its send raises AgentCommError or stays pending (the "
    "caller's timeout ends it), blocks no other send, and its late answer is never taken for another send's.",
)
def _silent_peer(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a, _b, c = links[:3]
        silent = asyncio.ensure_future(a.asend("b", "hang-1"))
        await asyncio.sleep(0.05)
        if silent.done() and silent.exception() is None:
            raise AssertionError(f"a send to a silent peer was answered {silent.result()!r}")
        try:
            # a peer that is silent holds up no send to another agent (it may queue its own messages behind it)
            for src, dst, task in ((a, "c", "while-1"), (c, "a", "while-2"), (a, "c", "while-3")):
                got = await asyncio.wait_for(src.asend(dst, task), 0.5)
                assert got == f"ack:{dst}:{task}", f"while a peer was silent, {task!r} was answered {got!r}"
        except TimeoutError:
            raise AssertionError("a send was held up by another send to a peer that is silent") from None
        done, _ = await asyncio.wait({silent}, timeout=0.2)
        if done:
            exc = silent.exception()
            if exc is None:
                raise AssertionError(f"a send to a silent peer gave the reply {silent.result()!r}")
            assert isinstance(exc, AgentCommError), (
                f"a send to a silent peer raised {type(exc).__name__}, not AgentCommError: {exc}"
            )
        else:
            silent.cancel()
            await asyncio.gather(silent, return_exceptions=True)
        peers.release()
        await asyncio.sleep(0.05)  # the late answer arrives now
        for src, dst, task in ((a, "b", "later-1"), (a, "c", "later-2"), (c, "b", "later-3"), (a, "b", "later-4")):
            got = await asyncio.wait_for(src.asend(dst, task), 0.5)
            assert got == f"ack:{dst}:{task}", f"after a silent peer answered late, {task!r} was answered {got!r}"

    _with_mesh(s, body)


def _group_links(s: AgentCommSubject) -> tuple[Peers, list[Any]]:
    return s.build()


@invariant(
    "AC-14",
    "A group message reaches exactly the members now: not the ones never invited, not the ones removed; a "
    "non-member, a removed member and anyone on a closed channel cannot publish.",
)
def _group_membership(s: AgentCommSubject) -> None:
    peers, links = _group_links(s)
    a, b, c = links[:3]
    for link in links:
        link.start()
    heard: dict[str, list[Any]] = {n: [] for n in NAMES}
    try:
        for name, link in zip(NAMES, links, strict=False):
            link.subscribe(lambda env, name=name: heard[name].append(env))

        def who(channel: str, tag: str) -> set[str]:
            return {n for n in NAMES if any(tag in str(e.body) for e in heard[n])}

        def short_members() -> set[str]:
            return {str(m).rsplit("/", 1)[-1] for m in a.members("room")}

        def must_refuse(link: Any, text: str, why: str) -> None:
            try:
                link.publish("room", text)
            except AgentCommError:
                pass
            except Exception as exc:
                raise AssertionError(f"{why}: raised {type(exc).__name__}, not AgentCommError") from exc
            else:
                raise AssertionError(f"{why}: the publish was accepted")
            assert not who("room", text), f"{why}: {sorted(who('room', text))} still received it"

        a.create_channel("room", [_short(b)])
        assert short_members() == {"a", "b"}, f"a channel of a and b has the members {short_members()}"
        a.publish("room", "one-msg")
        assert who("room", "one-msg") == {"b"}, f"a message to the group of a and b reached {who('room', 'one-msg')}"
        assert sum("one-msg" in str(e.body) for e in heard["b"]) == 1, "a member received the message more than once"
        must_refuse(c, "outsider-msg", "a non-member publishing")
        a.invite("room", _short(c))
        assert short_members() == {"a", "b", "c"}
        b.publish("room", "two-msg")
        assert who("room", "two-msg") == {"a", "c"}, f"a message from b reached {who('room', 'two-msg')}"
        a.remove("room", _short(b))
        assert short_members() == {"a", "c"}, f"after b was removed the members are {short_members()}"
        a.publish("room", "three-msg")
        assert who("room", "three-msg") == {"c"}, f"after b was removed a message reached {who('room', 'three-msg')}"
        must_refuse(b, "removed-msg", "a removed member publishing")
        a.close_channel("room")
        must_refuse(a, "closed-msg", "a publish on a closed channel")
        try:
            a.publish("no-such-room", "ghost-msg")
        except AgentCommError:
            pass
        else:
            raise AssertionError("a publish on a channel that was never made was accepted")
        assert not who("room", "ghost-msg")
    finally:
        _stop(links)


@invariant(
    "AC-15",
    "An agent that is paused sends nothing: a tool of the agent that would send to a peer is not run while the "
    "agent is paused, and sends again once it resumes.",
)
def _paused_sends_nothing(s: AgentCommSubject) -> None:
    # The pause gate is the kernel's: the real kernel runs a turn whose tool is a send through the link under test.
    import threading
    import time

    from mas.library.standard.plugins.design_patterns.react import ReactPlugin
    from mas.testkit.contracts.design_pattern_world import Engine, Subject, instance

    close: Callable[[], None]
    received: list[str] = []
    guard = threading.Lock()
    if s.has_mesh:
        peers, links = s.build()
        for link in links:
            getattr(link, "start", lambda: None)()
        a, target = links[0], "b"

        def count() -> int:
            return len(peers.log)

        def close() -> None:
            _stop(links)

    else:
        # a link with no mesh is exercised against its fake remote peer
        def note(task: str) -> str:
            with guard:
                received.append(task)
            return f"ack:{task}"

        remote = _remote(s, note, 5.0)
        a, target, close = remote.link, remote.target, remote.close

        def count() -> int:
            with guard:
                return len(received)

    class SendingEngine(Engine):
        async def ainvoke(self, io: Any) -> Any:
            if io.op != "LLM_CALL":
                await a.asend(target, f"sent-{count()}")
            return await super().ainvoke(io)

    world = Subject(ReactPlugin, "react", {"communication": {"peers": ["b", "c"]}})
    try:
        inst = instance(world, engine=SendingEngine())
        engine = inst.driver.engine
        inst.run_user_text("first", turn_id="t1")
        assert count() == 1, f"a running agent sent {count()} messages, not 1"
        for turn in range(2, 5):
            engine.reset_turn_state()
            inst.pause()
            before, calls = count(), engine.calls
            try:
                inst.run_user_text(f"paused-{turn}", turn_id=f"t{turn}")
            except SessionPaused:  # the input is refused, not dropped: the rule of a paused run
                pass
            time.sleep(0.12)  # a link that sends later, on its own, shows itself here
            assert count() == before, f"a paused agent sent {count() - before} message(s)"
            assert engine.calls == calls, "a paused agent ran a model or tool call"
            inst.resume()
            engine.reset_turn_state()
            inst.run_user_text(f"again-{turn}", turn_id=f"t{turn}b")
            assert count() == before + 1, "an agent that resumed did not send"
    finally:
        close()


def _remote(s: AgentCommSubject, handler: Callable[[str], str], timeout: float) -> Remote:
    build = s.remote or REMOTES.get(s.name)
    assert build is not None, (
        f"the subject {s.name!r} gives no fake remote peer for the link to talk to: give AgentCommSubject a remote "
        "(a handler and a timeout in, a Remote out) or register one in REMOTES"
    )
    return build(handler, timeout)


@invariant(
    "AC-16",
    "Over a real socket to a peer on another process or host: the reply is the peer's text intact, a peer that "
    "fails or is gone raises AgentCommError at once, and sends at the same time are never swapped.",
)
def _remote_peer(s: AgentCommSubject) -> None:
    import threading

    seen: list[str] = []
    lock = threading.Lock()

    def handler(task: str) -> str:
        with lock:
            seen.append(task)
        if task == "fail":
            raise RuntimeError("PEER-SECRET-TEXT")
        return f"ack:{task}"

    remote = _remote(s, handler, 5.0)

    async def body() -> None:
        link, target = remote.link, remote.target
        for task in ("x", "line1\nline2\r\n\ttab", "héllo wörld 日本語", "a" * 100_000, '{"json": [1, 2]}'):
            got = await link.asend(target, task)
            assert got == f"ack:{task}", f"a task of {len(task)} characters came back as {got[:60]!r}"
        try:
            got = await link.asend(target, "fail")
        except AgentCommError as exc:
            assert "PEER-SECRET-TEXT" not in str(exc), "the peer's own failure text was passed on in the error"
        except Exception as exc:
            raise AssertionError(f"a failed peer raised {type(exc).__name__}, not AgentCommError") from exc
        else:
            raise AssertionError(f"a peer that failed gave the reply {got!r}")
        assert await link.asend(target, "after") == "ack:after", "a peer's failure broke the next send"
        jobs = [f"job-{i}" for i in range(20)]
        replies = await asyncio.gather(*(link.asend(target, t) for t in jobs))
        assert replies == [f"ack:{t}" for t in jobs], f"sends at the same time were answered {replies[:3]}..."
        remote.kill()
        started = asyncio.get_running_loop().time()
        for _ in range(2):
            try:
                got = await asyncio.wait_for(link.asend(target, "gone"), 10)
            except AgentCommError:
                pass
            except TimeoutError:
                raise AssertionError("a send to a peer that is gone did not end in 10 s") from None
            except Exception as exc:
                raise AssertionError(f"a peer that is gone raised {type(exc).__name__}, not AgentCommError") from exc
            else:
                raise AssertionError(f"a peer that is gone answered {got!r}")
        assert asyncio.get_running_loop().time() - started < 8, "a peer that is gone took too long to be reported"

    try:
        _run(body())
    finally:
        remote.close()


@invariant(
    "AC-17",
    "A peer that accepts and then stays silent never holds the sender for ever: within the link's own timeout the "
    "send raises AgentCommError, the link serves the next send, and the peer's late answer is not taken for it.",
)
def _remote_silent_peer(s: AgentCommSubject) -> None:
    import threading

    gate = threading.Event()

    def handler(task: str) -> str:
        if task.startswith("hang"):
            gate.wait(4)
        return f"ack:{task}"

    remote = _remote(s, handler, 0.5)

    async def body() -> None:
        link, target = remote.link, remote.target
        assert await link.asend(target, "warm") == "ack:warm"
        try:
            got = await asyncio.wait_for(link.asend(target, "hang-1"), 2.5)
        except AgentCommError:
            pass
        except TimeoutError:
            raise AssertionError(
                "a send to a silent peer was still waiting after 2.5 s, the link's timeout is 0.5 s"
            ) from None
        except Exception as exc:
            raise AssertionError(f"a silent peer raised {type(exc).__name__}, not AgentCommError") from exc
        else:
            raise AssertionError(f"a send to a silent peer gave the reply {got!r}")
        gate.set()
        await asyncio.sleep(0.2)  # the late answer lands now
        for i in range(3):
            got = await asyncio.wait_for(link.asend(target, f"later-{i}"), 4)
            assert got == f"ack:later-{i}", f"after a silent peer answered late, send {i} was answered {got!r}"

    try:
        _run(body())
    finally:
        gate.set()
        remote.close()


def _links_of(s: AgentCommSubject) -> tuple[Peers | None, list[Any]]:
    """The links the subject builds (over fresh peers), or the link of its remote peer."""
    if s.has_mesh:
        peers, links = s.build()
        return peers, links
    build = s.remote or REMOTES.get(s.name)
    assert build is not None, f"the subject {s.name!r} gives no link to look at"
    remote = build(lambda task: task, 1.0)
    try:
        return None, [remote.link]
    finally:
        remote.close()


class _Bare:
    """A link that records what reaches it, with the sender it was handed, and declares what it is told to."""

    HONOURED_SEND_INTENTS = frozenset({"task", "ask", "inform", "publish"})

    def __init__(self, uses: frozenset[str]) -> None:
        self._uses = uses
        self.got: list[tuple[str, str, str]] = []

    def uses(self) -> frozenset[str]:
        return self._uses

    async def asend(self, target: str, message: str, *, context: SendContext | None = None, **_kw: Any) -> str:
        self.got.append((target, message, context.sender if context else ""))
        return "ok"


@invariant(
    "AC-18",
    "A delegation API the link did not declare (send, send_wait, sender, headers) is refused by the send tool with a "
    "typed error and one trace event, and the message is not sent with the part left out: a message that carries "
    "headers needs the link to declare it, and a send needs no more than the link declares.",
)
def _undeclared_delegation_refused(s: AgentCommSubject) -> None:
    from unittest import mock

    from mas.library.standard.plugins.system_tools.send import SendTool
    from mas.runtime.contracts import apis

    peers, links = _links_of(s)
    try:
        link = links[0]
        target = _short(links[1]) if len(links) > 1 else "b"
        sent = peers.log if peers is not None else []
        for declared_set in (link_uses(link), frozenset()):
            bad = probe_undeclared(
                "agent_comm",
                type(link).__name__,
                declared_set,
                SendTool.link_doors(),
                args={
                    "delegation.send": ((link, target, "gate"), {}),
                    "delegation.send_wait": ((link, target, "gate"), {}),
                    "delegation.headers": (({"x-gate": "1"},), {}),
                    "delegation.sender": (("a",), {}),
                    "delegation.answer": (("text",), {}),
                },
                probe=lambda: len(sent),
            )
            assert not bad, "; ".join(bad)
    finally:
        _stop(links)

    # the send tool, over a link that declares only what each round lists: what the message needs must be declared
    base = frozenset({"delegation.send", "delegation.send_wait"})
    cases = (
        (base, {"headers": {"x-gate": "1"}}, "delegation.headers"),
        (frozenset({"delegation.send"}), {"intent": "task"}, "delegation.send_wait"),
        (frozenset({"delegation.send_wait"}), {"intent": "inform"}, "delegation.send"),
    )
    for declares, extra, refused in cases:
        events: list[dict[str, Any]] = []
        wire = _Bare(declares)
        with mock.patch.object(apis, "_emit", events.append):
            host = SendTool(comm=wire, allowed_peers=("a", "b"))
            text = asyncio.run(host.asend("a", "gate", **extra))
        assert f"may not use '{refused}'" in str(text), f"{refused} was not declared and the host sent: {text!r}"
        assert [e.get("api") for e in events] == [refused], f"the host traced {[e.get('api') for e in events]}"
        assert not wire.got, f"{refused} was not declared and the message reached the link"
    # one that declares it is sent whole; one that does not declare the sender is handed none (nothing carries it)
    for declares, handed in ((base | {"delegation.sender", "delegation.headers"}, "a"), (base, "")):
        wire = _Bare(declares)
        host = SendTool(comm=wire, allowed_peers=("a", "b"))

        class _Ctx:
            agent_id = "a"
            manifest = None
            routes: dict = {}
            comm = None
            peer_descriptions: dict = {}

        got = asyncio.run(host.asend("b", "gate", intent="task", ctx=_Ctx()))
        assert got == "ok" and [g[2] for g in wire.got] == [handed], (
            f"sent {wire.got}: the sender handed was not {handed!r}"
        )


async def _context_seen(peers: Peers, link: Any, target: str, task: str, **kw: Any) -> str:
    """Send one delegation and say in which context the peer served it."""
    await link.asend(target, task, **kw)
    served = [m["context"] for m in peers.received(target) if m["task"] == task]
    assert len(served) == 1, f"{task!r} was served {len(served)} times"
    return served[0]


@invariant(
    "AC-19",
    "The same agent asking the same peer again from the same session, and the same parent context, carries on in the "
    "same context of the peer: one conversation.",
)
def _context_continues(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        with bound_session("session-1"):
            first = await _context_seen(peers, a, "b", "first")
            again = await _context_seen(peers, a, "b", "again")
        assert first, "the peer was given no context to keep the conversation in"
        assert first == again, f"the second ask went to context {again!r}, the first to {first!r}"
        with bound_session("session-1"), bound_context("parent"):
            inside = await _context_seen(peers, a, "b", "inside-1")
            inside_again = await _context_seen(peers, a, "b", "inside-2")
        assert inside == inside_again, f"inside one context, the asks went to {inside!r} and {inside_again!r}"

    _with_mesh(s, body)


@invariant(
    "AC-20",
    "Two delegations that differ in session, parent context, sender or recipient never reach the same context of a "
    "peer: separate callers never share a conversation.",
)
def _contexts_are_isolated(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a, _b, c = links[:3]
        reached: dict[str, str] = {}
        for label, session, parent, link, target in (
            ("session 1, a to b", "session-1", "", a, "b"),
            ("session 2, a to b", "session-2", "", a, "b"),
            ("session 1, a to c", "session-1", "", a, "c"),
            ("session 1, c to b", "session-1", "", c, "b"),
            ("session 1 in parent 1, a to b", "session-1", "parent-1", a, "b"),
            ("session 1 in parent 2, a to b", "session-1", "parent-2", a, "b"),
            ("session 2 in parent 1, a to b", "session-2", "parent-1", a, "b"),
        ):
            with bound_session(session), bound_context(parent):
                reached[label] = await _context_seen(peers, link, target, label)
        by_target: dict[tuple[str, str], list[str]] = {}
        for label, context in reached.items():
            by_target.setdefault((label.rsplit(" ", 1)[-1], context), []).append(label)
        shared = [labels for labels in by_target.values() if len(labels) > 1]
        assert not shared, f"these delegations reached one context of the same peer: {shared}"

    _with_mesh(s, body)


@invariant(
    "AC-21",
    "A context the caller names is the context the peer serves the message in, as it was written.",
)
def _named_context_arrives(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        with bound_session("session-1"):
            for i, name in enumerate(("conversation-1", "id-é", "x" * 64)):
                got = await _context_seen(peers, a, "b", f"named-{i}", context_id=name)
                assert got == name, f"the context {name[:12]!r} reached the peer as {got[:12]!r}"

    _with_mesh(s, body)


@invariant(
    "AC-22",
    "A send made in a trace arrives in that trace: the receiver sees the sender's trace id, two traces sent at once "
    "do not mix, and a send that belongs to no trace is not put in one of the others.",
)
def _trace_arrives(s: AgentCommSubject) -> None:
    from mas.runtime.contracts.agent_comm import trace_of

    async def body(peers: Peers, links: list[Any]) -> None:
        a = links[0]
        one, two = "1" * 32, "2" * 32

        async def send(trace: str, task: str) -> None:
            with bound_headers({"traceparent": f"00-{trace}-{'a' * 16}-01"}):
                await a.asend("b", task)

        await asyncio.gather(send(one, "in-one"), send(two, "in-two"))
        await a.asend("b", "in-none")
        arrived = {m["task"]: trace_of(m["headers"].get("traceparent")) for m in peers.received("b")}
        assert arrived.get("in-one") == one, f"a send made in trace {one[:4]}.. arrived in {arrived.get('in-one')!r}"
        assert arrived.get("in-two") == two, f"a send made in trace {two[:4]}.. arrived in {arrived.get('in-two')!r}"
        assert arrived.get("in-none") not in (one, two), "a send made in no trace arrived in the trace of another"

    _with_mesh(s, body)


@invariant(
    "AC-23",
    "A stack over a link that carries no headers does not drop the trace in silence: a send that belongs to a trace "
    "is refused (provenance.not_carried) or, when the stack is told to report, goes without it and leaves one "
    "provenance_not_carried event; a send that belongs to no trace goes through either way.",
)
def _untraceable_hop(s: AgentCommSubject) -> None:
    from unittest import mock

    from mas.runtime.transport import emit

    peers, links = _links_of(s)
    _stop(links)
    stack_class = type(links[0])
    no_headers = frozenset({"delegation.send", "delegation.send_wait", "delegation.sender"})
    in_trace = {"traceparent": "00-" + "3" * 32 + "-" + "b" * 16 + "-01"}

    class _Headerless(_Bare):
        agent_id = "a"

        def capabilities(self) -> dict[str, bool]:
            return {}

    refusing = _Headerless(no_headers)
    stack = stack_class(layers=[refusing])
    asyncio.run(stack.asend("b", "no-trace"))
    assert [g[1] for g in refusing.got] == ["no-trace"], "a send that belongs to no trace was refused"

    async def traced(link: Any, task: str) -> Any:
        with bound_headers(in_trace):
            return await link.asend("b", task)

    try:
        asyncio.run(traced(stack, "traced"))
    except AgentCommError as exc:
        assert "provenance.not_carried" in str(exc), f"the refusal does not say why: {exc}"
    else:
        raise AssertionError("a send in a trace went over a link that carries no headers, and nothing said so")
    assert [g[1] for g in refusing.got] == ["no-trace"], "the refused send reached the link"

    reporting = _Headerless(no_headers)
    events: list[Any] = []
    with (
        mock.patch.object(emit, "is_enabled", lambda: True),
        mock.patch.object(emit, "emit_transport", events.append),
    ):
        asyncio.run(traced(stack_class(layers=[reporting], untraced="report"), "reported"))
    assert [g[1] for g in reporting.got] == ["reported"], "a reported send did not go"
    named = [e for e in events if e.attributes.get("event") == "provenance_not_carried"]
    assert len(named) == 1, f"{len(named)} provenance_not_carried events for one send that lost its trace"


def _received(peers: Peers) -> int:
    return sum(len(peers.received(n)) for n in NAMES)


@invariant(
    "AC-24",
    "alist_agents() answers the agent ids the link serves: distinct non-empty text, the same on every ask, and no "
    "message goes to any peer to find out.",
)
def _lists_agents(s: AgentCommSubject) -> None:
    async def body(peers: Peers, links: list[Any]) -> None:
        for link in links[:3]:
            before = _received(peers)
            first = await link.alist_agents()
            assert isinstance(first, (list, tuple)) and all(isinstance(n, str) and n.strip() for n in first), (
                f"alist_agents() answered {first!r}"
            )
            assert len(set(first)) == len(first), f"alist_agents() names an agent twice: {list(first)}"
            assert list(await link.alist_agents()) == list(first), "alist_agents() changed between two asks"
            assert _received(peers) == before, "alist_agents() sent a message to a peer"

    _with_mesh(s, body)


@invariant(
    "AC-25",
    "probe() answers a Probe, ok for a link that is up, never raises, also when the link is stopped, and sends no "
    "message to any peer.",
)
def _probes(s: AgentCommSubject) -> None:
    from mas.runtime.reliability.provider_caps import Probe

    async def body(peers: Peers, links: list[Any]) -> None:
        before = _received(peers)
        for link in links[:3]:
            got = await link.probe()
            assert isinstance(got, Probe) and got.ok is True, f"a live link probed as {got!r}"
        assert _received(peers) == before, "probe() sent a message to a peer"
        stopped = links[0]
        _stop([stopped])
        try:
            got = await stopped.probe()
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"probe() of a stopped link raised {type(exc).__name__}") from exc
        assert isinstance(got, Probe), f"a stopped link probed as {got!r}"

    _with_mesh(s, body)


def declared(subject: AgentCommSubject) -> set[str]:
    """The optional features the link declares, read from what its class says (``USES`` and capabilities), not tried.

    ``sender`` and ``headers`` hold when the link declares ``delegation.sender`` / ``delegation.headers``; ``group`` is
    the capability flag; ``remote`` holds unless the link says ``IN_PROCESS = True``. A subject with no mesh is read
    from the link of its remote peer."""
    if subject.has_mesh:
        links = subject.build()[1]
    else:
        build = subject.remote or REMOTES.get(subject.name)
        if build is None:
            return {
                "remote"
            }  # nothing declares it in-process: the remote-peer checks apply, and report what is missing
        remote = build(lambda task: task, 1.0)
        try:
            links = [remote.link]
        finally:
            remote.close()
    found: set[str] = set()
    if all("delegation.sender" in link_uses(link) for link in links):
        found.add("sender")
    if all("delegation.headers" in link_uses(link) for link in links):
        found.add("headers")
    if all((read_capabilities(link) or {}).get("group") for link in links):
        found.add("group")
    if not _declares_in_process(links):
        found.add("remote")
    from mas.library.standard.plugins.agentcomm.stack import StackAgentComm

    if all(isinstance(link, StackAgentComm) for link in links):
        found.add("stacks")
    if all(callable(getattr(link, "alist_agents", None)) for link in links):
        found.add("listing")
    if all(callable(getattr(link, "probe", None)) for link in links):
        found.add("probe")
    return found


KIT = Kit(INVARIANTS, "agent_comm", declared)
run_invariants = KIT.run


class AgentCommConformance(Conformance):
    """Pytest mixin: subclass it, set ``mesh`` (``Peers`` in, three links out), and every invariant runs."""

    kit = KIT

    mesh: Mesh | None = None
    remote: RemoteBuilder | None = None
    plugin_name: str = "link"

    def _subject(self) -> AgentCommSubject:
        mesh = type(self).__dict__.get("mesh") or self.mesh
        remote = type(self).__dict__.get("remote") or self.remote
        return AgentCommSubject(lambda: None, self.plugin_name, mesh, remote)
