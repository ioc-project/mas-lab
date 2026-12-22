#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_comm kit is mutation-tested: each broken link turns its named invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.context import mint_context, outgoing_context
from mas.library.standard.lib.comm.headers import bound_headers, get_headers, merge_headers
from mas.runtime.contracts.agent_comm import (
    AgentCommError,
    SendContext,
    bound_context,
    bound_inbound,
    current_context,
)
from mas.runtime.registry import get_registry
from mas.runtime.reliability.provider_caps import Probe
from mas.testkit.contracts.agent_comm import (
    INVARIANTS,
    MESHES,
    NAMES,
    REMOTES,
    AgentCommConformance,
    AgentCommSubject,
    Peers,
    Remote,
    check_agent_comm,  # noqa: F401  (kept importable)
    run_invariants,
)

INTENTS = {"", "task"}


class GoodLink:
    """A reference link: routes by name, says who sent, carries hop headers, answers a resent id once."""

    IN_PROCESS = True  # it hands messages to the kit's peers in this process: no remote peer
    USES = frozenset(
        {"delegation.send", "delegation.send_wait", "delegation.answer", "delegation.sender", "delegation.headers"}
    )

    def __init__(self, agent_id: str, peers: Peers, directory: dict) -> None:
        self.agent_id = agent_id
        self.peers = peers
        self.directory = directory
        self._answers: dict[tuple[str, str], str] = {}
        self._stopped = False

    def capabilities(self) -> dict[str, bool]:
        return capability_set(unicast=True)

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    async def alist_agents(self) -> list[str]:
        return [n for n in NAMES if n != self.agent_id]

    async def probe(self) -> Probe:
        return Probe(ok=True)

    def _route(self, target: str, sender: str) -> str:
        if target not in NAMES:
            raise AgentCommError(f"no agent {target!r}")
        return target

    def _sender(self, context: SendContext | None) -> str:
        return self.agent_id

    def _ambient(self, headers: dict | None, context: SendContext | None) -> dict:
        explicit = headers if headers is not None else (dict(context.headers) if context else {})
        return merge_headers(explicit)

    def _reply(self, target: str, task: str, sender: str, intent: str) -> Any:
        return self._call(target, task, sender, intent)

    async def _call(self, target: str, task: str, sender: str, intent: str) -> str:
        try:
            return await self.peers.serve(target, task)
        except Exception as exc:
            raise AgentCommError(f"the peer failed: {type(exc).__name__}") from exc

    async def asend(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        intent = context.intent if context else ""
        self._check_intent(intent)
        target = self._route(str(target_agent_id), self.agent_id)
        mid = context.message_id if context else ""
        if mid and (self.agent_id, mid) in self._answers:
            return self._answers[(self.agent_id, mid)]
        sender = self._sender(context)
        served_in = self._context(context_id, sender, target, intent or "task")
        with (
            bound_headers(self._ambient(headers, context)),
            bound_inbound(sender=sender, intent=intent or "task"),
            bound_context(served_in),
        ):
            reply = await self._reply(target, task, sender, intent)
        if mid:
            self._answers[(self.agent_id, mid)] = reply
        return reply

    def _context(self, explicit: str, sender: str, target: str, intent: str) -> str:
        return outgoing_context(explicit, sender, target, intent)

    def _check_intent(self, intent: str) -> None:
        if intent not in INTENTS:
            raise AgentCommError(f"unknown intent {intent[:20]!r}")


class ListsByAsking(GoodLink):
    async def alist_agents(self):
        names = await super().alist_agents()
        await self.peers.serve(names[0], "who are you")  # a message to find out
        return names


class ListsTwice(GoodLink):
    async def alist_agents(self):
        names = await super().alist_agents()
        return [*names, names[0]]


class ListsDifferently(GoodLink):
    n = 0

    async def alist_agents(self):
        type(self).n += 1
        return [f"agent-{self.n}"]


class ProbeSends(GoodLink):
    async def probe(self):
        await self.peers.serve("b", "ping")
        return Probe(ok=True)


class ProbeRaisesWhenStopped(GoodLink):
    def stop(self) -> None:
        self._stopped = True

    async def probe(self):
        if self._stopped:
            raise AgentCommError("stopped")
        return Probe(ok=True)


class ProbeNeverOk(GoodLink):
    async def probe(self):
        return Probe(ok=False, error="no")


def good_mesh(cls: type = GoodLink) -> Any:
    def build(peers: Peers) -> list[Any]:
        directory: dict = {}
        return [cls(n, peers, directory) for n in NAMES]

    return build


class ForgetsSession(GoodLink):
    """Mints a peer's context without the session: two sessions meet in one context."""

    def _context(self, explicit: str, sender: str, target: str, intent: str) -> str:
        return explicit or mint_context(current_context(), "", sender, target)


class NewContextEachTime(GoodLink):
    """Opens a new context for every ask: the peer never continues a conversation."""

    def _context(self, explicit: str, sender: str, target: str, intent: str) -> str:
        return explicit or f"ctx-{uuid.uuid4().hex}"


class RewritesContext(GoodLink):
    """Puts its own context where the caller named one."""

    def _context(self, explicit: str, sender: str, target: str, intent: str) -> str:
        return outgoing_context("", sender, target, intent)


class Misroutes(GoodLink):
    def _route(self, target, sender):
        return "b" if (sender, target) == ("c", "a") else super()._route(target, sender)


class AnswersNothing(GoodLink):
    def _route(self, target, sender):
        if target not in NAMES:
            raise _Swallow
        return target

    async def asend(self, target_agent_id, task, **kw):
        try:
            return await super().asend(target_agent_id, task, **kw)
        except _Swallow:
            return ""


class _Swallow(Exception):
    pass


class ReturnsFailure(GoodLink):
    async def _call(self, target, task, sender, intent):
        try:
            return await self.peers.serve(target, task)
        except Exception as exc:
            return f"error: {exc}"


class DropsSender(GoodLink):
    """Tells the receiver nobody sent it, and does not declare that it carries no sender."""

    def _sender(self, context):
        return None


class DropsHeaders(GoodLink):
    """Carries no headers at all, and does not declare it."""

    def _ambient(self, headers, context):
        return {}


class DeclaresNoSender(DropsSender):
    USES = GoodLink.USES - {"delegation.sender"}


class DeclaresNoHeaders(DropsHeaders):
    USES = GoodLink.USES - {"delegation.headers"}


class OverAWire(GoodLink):
    """Declares no IN_PROCESS: it talks to a peer elsewhere, and the subject gives no fake one."""

    IN_PROCESS = False


class TrustsCaller(GoodLink):
    def _sender(self, context):
        return context.sender if context and context.sender else self.agent_id


class Truncates(GoodLink):
    async def _call(self, target, task, sender, intent):
        return await super()._call(target, task[:50_000], sender, intent)


class SharedCell(GoodLink):
    last: str = ""

    async def _call(self, target, task, sender, intent):
        type(self).last = await self.peers.serve(target, task)
        await asyncio.sleep(0.001)
        return type(self).last


class LeaksAmbient(GoodLink):
    def _ambient(self, headers, context):
        return {**get_headers(), **(headers or {})}


class EditsHeaders(GoodLink):
    async def asend(self, target_agent_id, task, **kw):
        if kw.get("headers") is not None:
            kw["headers"]["x-seen"] = "1"
        return await super().asend(target_agent_id, task, **kw)


class AnyIntent(GoodLink):
    def _check_intent(self, intent):
        pass


class NoFlags(GoodLink):
    def capabilities(self):
        return {"unicast": True}


class StopsOnce(GoodLink):
    def stop(self):
        assert not self._stopped, "already stopped"
        self._stopped = True


class Remembers(GoodLink):
    seen: set = set()

    async def _call(self, target, task, sender, intent):
        reply = await super()._call(target, task, sender, intent)
        key = (self.agent_id, task)
        again = key in self.seen
        self.seen.add(key)
        return "dup" if again and task in {"one", "two", "three"} else reply


class Redelivers(GoodLink):
    async def asend(self, target_agent_id, task, **kw):
        ctx = kw.get("context")
        if ctx is not None and ctx.message_id:
            kw["context"] = SendContext(**{**{f: getattr(ctx, f) for f in ("headers", "intent", "sender")}})
        return await super().asend(target_agent_id, task, **kw)


class GivesUp(GoodLink):
    """Answers with an empty text when the peer takes too long."""

    async def _call(self, target, task, sender, intent):
        try:
            return await asyncio.wait_for(super()._call(target, task, sender, intent), 0.02)
        except TimeoutError:
            return ""


class OneAtATime(GoodLink):
    """Serves every send of the process through one lock: a silent peer holds up everyone."""

    async def _call(self, target, task, sender, intent):
        if not hasattr(self.peers, "lock"):
            self.peers.lock = asyncio.Lock()
        async with self.peers.lock:
            return await super()._call(target, task, sender, intent)


class TakesTheLateAnswer(GoodLink):
    """Keeps the answers of a peer in a box and hands out the oldest: a late answer goes to the next send."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.boxes: dict[str, list[str]] = {}

    async def _call(self, target, task, sender, intent):
        box = self.boxes.setdefault(target, [])

        async def run() -> None:
            box.append(await self.peers.serve(target, task))

        await asyncio.shield(asyncio.ensure_future(run()))
        return box.pop(0)


class _Heard:
    def __init__(self, body: str) -> None:
        self.body = body


class GoodGroupLink(GoodLink):
    """A reference group link: a channel has members, only members publish, only the other members hear."""

    def capabilities(self) -> dict[str, bool]:
        return capability_set(unicast=True, group=True)

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.channels = self.directory.setdefault("channels", {})
        self.nodes = self.directory.setdefault("nodes", {})
        self.nodes[self.agent_id] = self
        self.heard: list[Any] = []

    def subscribe(self, callback: Any) -> None:
        self.heard.append(callback)

    def create_channel(self, name: str, members: list[str], options: Any = None) -> str:
        self.channels[name] = {"members": {*members, self.agent_id}, "mod": self.agent_id, "closed": False}
        return name

    def _mod(self, channel: str) -> dict:
        state = self.channels.get(channel)
        if state is None or state["mod"] != self.agent_id:
            raise AgentCommError("not the moderator")
        return state

    def invite(self, channel: str, member: str) -> None:
        self._mod(channel)["members"].add(member)

    def remove(self, channel: str, member: str) -> None:
        self._mod(channel)["members"].discard(member)

    def close_channel(self, channel: str) -> None:
        self._mod(channel)["closed"] = True

    def members(self, channel: str) -> list[str]:
        return sorted(self.channels[channel]["members"])

    def _may_publish(self, state: dict) -> bool:
        return self.agent_id in state["members"]

    def _hears(self, state: dict) -> list[str]:
        return [m for m in state["members"] if m != self.agent_id]

    def publish(self, channel: str, payload: str, **kw: Any) -> dict:
        state = self.channels.get(channel)
        if state is None or state["closed"] or not self._may_publish(state):
            raise AgentCommError("cannot publish")
        for member in self._hears(state):
            for callback in self.nodes[member].heard:
                callback(_Heard(payload))
        return {"channel": channel}


class HearsAll(GoodGroupLink):
    def _hears(self, state):
        return [m for m in self.nodes if m != self.agent_id]


class AnyonePublishes(GoodGroupLink):
    def _may_publish(self, state):
        return True


class RemovedStillHear(GoodGroupLink):
    def remove(self, channel, member):
        self._mod(channel)  # forgets to take the member out


class ClosedStillOpen(GoodGroupLink):
    def close_channel(self, channel):
        self._mod(channel)


class ResendsLater(GoodLink):
    """Keeps a copy of every message and sends it once more a little later, from its own timer."""

    async def _call(self, target, task, sender, intent):
        reply = await super()._call(target, task, sender, intent)
        loop = asyncio.get_running_loop()
        loop.call_later(0.03, lambda: asyncio.ensure_future(self.peers.serve(target, task + "-again")))
        return reply


class FakeRemote:
    """A reference link over a thread that stands for the socket: the handler runs in another thread."""

    def __init__(self, handler, timeout: float) -> None:
        self.handler, self.timeout = handler, timeout
        self.agent_id = "remote-link"
        self.dead = False

    def capabilities(self) -> dict[str, bool]:
        return capability_set(unicast=True)

    def _fail(self, exc: Exception) -> Exception:
        return AgentCommError(f"the peer failed: {type(exc).__name__}")

    async def _ask(self, task: str) -> str:
        if self.dead:
            raise AgentCommError("the peer is gone")
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.handler, task), self.timeout)
        except TimeoutError:
            raise AgentCommError("the peer timed out") from None
        except Exception as exc:
            raise self._fail(exc) from None

    async def asend(self, target, task, **kw):
        return await self._ask(task)

    def stop(self) -> None:
        pass


class RemoteLeaksPeerText(FakeRemote):
    def _fail(self, exc):
        return AgentCommError(f"the peer failed: {exc}")


class RemoteReturnsFailure(FakeRemote):
    async def _ask(self, task):
        try:
            return await super()._ask(task)
        except AgentCommError as exc:
            return f"error: {exc}"


class RemoteSwaps(FakeRemote):
    last = ""

    async def _ask(self, task):
        reply = await super()._ask(task)
        type(self).last, reply = reply, type(self).last or reply
        return reply


class RemoteRawError(FakeRemote):
    async def _ask(self, task):
        if self.dead:
            raise ConnectionRefusedError("refused")
        return await super()._ask(task)


class RemoteWaitsForever(FakeRemote):
    async def _ask(self, task):
        try:
            return await asyncio.to_thread(self.handler, task)
        except Exception as exc:
            raise self._fail(exc) from None


class RemoteTakesLateAnswer(FakeRemote):
    """Keeps the answers in a box and gives the oldest: the late answer of a silent peer goes to the next send."""

    def __init__(self, *a):
        super().__init__(*a)
        self.box: list[str] = []

    async def _ask(self, task):
        async def run() -> None:
            self.box.append(await asyncio.to_thread(self.handler, task))

        fut = asyncio.ensure_future(run())
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.timeout)
        except TimeoutError:
            raise AgentCommError("the peer timed out") from None
        except Exception as exc:
            raise self._fail(exc) from None
        return self.box.pop(0)


def fake_remote(cls: type):
    def build(handler, timeout: float) -> Remote:
        link = cls(handler, timeout)

        def kill() -> None:
            link.dead = True

        return Remote(link, "worker", kill, lambda: None)

    return build


def verdict(cls: type, inv_id: str) -> str:
    if issubclass(cls, FakeRemote):
        subject = AgentCommSubject(lambda: None, cls.__name__, None, fake_remote(cls))
    else:
        subject = AgentCommSubject(lambda: None, cls.__name__, good_mesh(cls))
    return one_row(run_invariants(subject, [inv_id]))[2]


# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL = {
    Misroutes: {"AC-06", "AC-11", "AC-13"},
    SharedCell: set(),
    RemoteReturnsFailure: {"AC-17"},
    RemoteRawError: set(),
    RemoteSwaps: {"AC-17"},
    RemoteWaitsForever: {"AC-16"},
    RemoteTakesLateAnswer: {"AC-16"},
    Remembers: set(),
    DropsSender: {"AC-19", "AC-20"},  # no sender, so no minted context: the peer is given none
    DropsHeaders: {"AC-07", "AC-22"},
}

MUTANTS = [
    (Misroutes, "AC-01"),
    (AnswersNothing, "AC-02"),
    (ReturnsFailure, "AC-03"),
    (TrustsCaller, "AC-04"),
    (DropsSender, "AC-04"),
    (DropsHeaders, "AC-07"),
    (DropsHeaders, "AC-22"),
    (Truncates, "AC-05"),
    (SharedCell, "AC-06"),
    (LeaksAmbient, "AC-07"),
    (EditsHeaders, "AC-08"),
    (AnyIntent, "AC-09"),
    (NoFlags, "AC-10"),
    (NewContextEachTime, "AC-19"),
    (ForgetsSession, "AC-20"),
    (RewritesContext, "AC-21"),
    (Remembers, "AC-11"),
    (Redelivers, "AC-12"),
    (GivesUp, "AC-13"),
    (HearsAll, "AC-14"),
    (AnyonePublishes, "AC-14"),
    (RemovedStillHear, "AC-14"),
    (ClosedStillOpen, "AC-14"),
    (ResendsLater, "AC-15"),
    (RemoteLeaksPeerText, "AC-16"),
    (RemoteReturnsFailure, "AC-16"),
    (RemoteSwaps, "AC-16"),
    (RemoteRawError, "AC-16"),
    (RemoteWaitsForever, "AC-17"),
    (RemoteTakesLateAnswer, "AC-17"),
    (OneAtATime, "AC-13"),
    (TakesTheLateAnswer, "AC-13"),
    (ListsByAsking, "AC-24"),
    (ListsTwice, "AC-24"),
    (ListsDifferently, "AC-24"),
    (ProbeSends, "AC-25"),
    (ProbeRaisesWhenStopped, "AC-25"),
    (ProbeNeverOk, "AC-25"),
]


def test_good_is_correct() -> None:
    asked = [i for i in INVARIANTS if i not in {"AC-16", "AC-17", "AC-23"}]
    assert {i: verdict(GoodGroupLink, i) for i in asked} == dict.fromkeys(asked, "ok")
    assert verdict(GoodGroupLink, "AC-23") == OUTSIDE  # a link that is not a stack is not asked about a stack's refusal
    assert verdict(GoodLink, "AC-14") == OUTSIDE  # a link that declares no group is not asked about groups
    assert {verdict(FakeRemote, i) for i in ("AC-16", "AC-17")} == {"ok"}
    assert {verdict(GoodLink, i) for i in ("AC-16", "AC-17")} == {OUTSIDE}  # in-process: no remote peer to ask about
    assert verdict(OverAWire, "AC-16") == "fail"  # remote, and the subject gives no fake peer


def test_a_subject_that_gives_no_mesh_fails_the_mesh_invariants() -> None:
    rows = run_invariants(AgentCommSubject(lambda: None, "nameless"), ["AC-01", "AC-04"])
    assert {r[2] for r in rows} == {"fail"}, rows
    assert all("mesh" in r[3] for r in rows), rows


def test_a_subject_that_gives_no_remote_peer_fails_the_remote_invariants() -> None:
    rows = run_invariants(AgentCommSubject(lambda: None, "nameless"), ["AC-16", "AC-17"])
    assert {r[2] for r in rows} == {"fail"}, rows
    assert all("remote peer" in r[3] for r in rows), rows


def test_a_link_that_cannot_stop_twice_is_caught() -> None:
    assert verdict(StopsOnce, "AC-10") in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    # a subject that is only a fake remote peer gives no mesh, so only the remote-peer invariants concern it
    asked = ("AC-16", "AC-17") if issubclass(cls, FakeRemote) else tuple(INVARIANTS)
    red = {i for i in asked if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    # AC-18 (the delegation gate) is mutated in test_api_gate_delegation_inbox_state_catches.py
    # AC-23 (a stack that cannot carry the trace) is mutated in test_a_stack_that_drops_the_trace_in_silence_is_caught
    assert {i for _, i in MUTANTS} | {"AC-18", "AC-23"} == set(INVARIANTS)


class _Wrapped:
    """An endpoint of the real a2a mesh with one thing broken on the way out."""

    def __init__(self, inner, route=lambda t: t, headers=lambda h: h, reply=lambda r: r, context=None) -> None:
        self._inner, self._route, self._headers, self._reply = inner, route, headers, reply
        self._context = context

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def asend(self, target, task, *, headers=None, **kw):
        if self._context is not None:
            kw["context_id"] = self._context(kw.get("context_id", ""))
        return self._reply(await self._inner.asend(self._route(target), task, headers=self._headers(headers), **kw))


def _broken_a2a(**breaks):
    from mas.testkit.contracts.agent_comm import _a2a_mesh

    return lambda peers: [_Wrapped(link, **breaks) for link in _a2a_mesh(peers)]


A2A_MUTANTS = {
    "AC-01": {"route": lambda t: {"b": "c"}.get(t, t)},
    "AC-05": {"reply": lambda r: r[:20]},
    "AC-07": {"headers": lambda h: None},
    "AC-19": {"context": lambda explicit: explicit or uuid.uuid4().hex},
    "AC-21": {"context": lambda explicit: ""},
}


def test_the_a2a_mesh_holds_and_a_broken_one_is_caught() -> None:
    pytest.importorskip("library_ioa.plugins.a2a.agent_comm")
    ids = list(A2A_MUTANTS)
    rows = run_invariants(AgentCommSubject(lambda: None, "a2a"), ids)
    assert {r[0]: r[2] for r in rows} == dict.fromkeys(ids, "ok"), "a2a: every one of these invariants runs and holds"
    for inv_id, breaks in A2A_MUTANTS.items():
        (row,) = run_invariants(AgentCommSubject(lambda: None, "a2a", _broken_a2a(**breaks)), [inv_id])
        assert row[2] in ("fail", "error"), f"{inv_id}: a broken a2a mesh was not caught ({row[2]})"


def test_a_stack_that_drops_the_trace_in_silence_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: the stack sends over a link that carries no headers as if it did, and says nothing."""
    from mas.library.standard.lib.stack.core import Stack

    stack = AgentCommSubject(lambda: None, "stack")
    assert one_row(run_invariants(stack, ["AC-23"]))[2] == "ok"
    monkeypatch.setattr(Stack, "_carries_headers", lambda self: True)
    assert one_row(run_invariants(stack, ["AC-23"]))[2] in ("fail", "error")


def test_a_link_that_declares_it_carries_no_sender_or_no_headers_is_not_asked_about_them() -> None:
    # a link that drops the sender or the headers WITHOUT declaring it fails (DropsSender, DropsHeaders); one that
    # declares it leaves the invariant out of its certificate
    assert verdict(DeclaresNoSender, "AC-04") == OUTSIDE
    assert verdict(DeclaresNoHeaders, "AC-07") == OUTSIDE


def test_a_link_inside_the_process_declares_it() -> None:
    from mas.library.standard.plugins.agentcomm.stack import StackAgentComm

    for name in ("local", "local_group", "stack"):
        links = AgentCommSubject(lambda: None, name).build()[1]
        assert all(link.IN_PROCESS is True for link in links), name
        assert run_invariants(AgentCommSubject(lambda: None, name), ["AC-16", "AC-17"]) == []

    # a stack takes what its bottom link declares: over a link that does not declare it, it is not in-process
    class Wire(GoodLink):
        IN_PROCESS = False

    over_wire = StackAgentComm(layers=[Wire("a", Peers(), {})])
    assert over_wire.IN_PROCESS is False
    # a link that does not declare it is not taken for an in-process one
    assert verdict(OverAWire, "AC-17") == "fail"


def test_a_remote_link_does_not_declare_it_is_in_process() -> None:
    for module, cls in (
        ("library_ioa.plugins.a2a.agent_comm", "A2AAgentComm"),
        ("library_ioa.plugins.slim.agent_comm", "SlimAgentComm"),
    ):
        try:
            mod = __import__(module, fromlist=[cls])
        except ImportError:
            continue
        assert getattr(getattr(mod, cls), "IN_PROCESS", False) is not True, cls


class TestGoodConformance(AgentCommConformance):
    mesh = staticmethod(good_mesh(GoodGroupLink))
    remote = staticmethod(fake_remote(FakeRemote))


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "agent_comm")


def test_every_registered_link_has_a_mesh_or_a_remote() -> None:
    assert [n for n in _registered() if n not in MESHES and n not in REMOTES] == []
