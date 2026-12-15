#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_comm kit is mutation-tested: each broken link turns its named invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.headers import bound_headers, get_headers, merge_headers
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext, bound_inbound
from mas.runtime.registry import get_registry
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
        with bound_headers(self._ambient(headers, context)), bound_inbound(sender=sender, intent=intent or "task"):
            reply = await self._reply(target, task, sender, intent)
        if mid:
            self._answers[(self.agent_id, mid)] = reply
        return reply

    def _check_intent(self, intent: str) -> None:
        if intent not in INTENTS:
            raise AgentCommError(f"unknown intent {intent[:20]!r}")


def good_mesh(cls: type = GoodLink) -> Any:
    def build(peers: Peers) -> list[Any]:
        directory: dict = {}
        return [cls(n, peers, directory) for n in NAMES]

    return build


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
    (row,) = run_invariants(subject, [inv_id])
    return row[2]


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
}

MUTANTS = [
    (Misroutes, "AC-01"),
    (AnswersNothing, "AC-02"),
    (ReturnsFailure, "AC-03"),
    (TrustsCaller, "AC-04"),
    (Truncates, "AC-05"),
    (SharedCell, "AC-06"),
    (LeaksAmbient, "AC-07"),
    (EditsHeaders, "AC-08"),
    (AnyIntent, "AC-09"),
    (NoFlags, "AC-10"),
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
]


def test_good_is_correct() -> None:
    assert {i: verdict(GoodGroupLink, i) for i in INVARIANTS if i not in {"AC-16", "AC-17"}} == dict.fromkeys(
        (i for i in INVARIANTS if i not in {"AC-16", "AC-17"}), "ok"
    )
    assert verdict(GoodLink, "AC-14") == "skip"  # a link that declares no group is not asked about groups
    assert {verdict(FakeRemote, i) for i in ("AC-16", "AC-17")} == {"ok"}
    assert verdict(GoodLink, "AC-16") == "skip"


def test_a_link_that_cannot_stop_twice_is_caught() -> None:
    assert verdict(StopsOnce, "AC-10") in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")
    red = {i for i in INVARIANTS if i != inv_id and verdict(cls, i) in ("fail", "error")}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(AgentCommConformance):
    mesh = staticmethod(good_mesh(GoodGroupLink))
    remote = staticmethod(fake_remote(FakeRemote))


# Registered links that break an invariant: a finding, kept visible, never weakened away.
KNOWN = {
    ("local_group", "AC-12"): "a resend with the same message id is delivered again and gets a new answer",
}
# Registered links the kit cannot exercise offline: the reason.
NOT_HERMETIC: dict[str, str] = {}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "agent_comm")


def test_every_registered_link_has_a_mesh_or_a_reason() -> None:
    assert [n for n in _registered() if n not in MESHES and n not in REMOTES and n not in NOT_HERMETIC] == []


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
@pytest.mark.parametrize("name", [n for n in _registered() if n in MESHES or n in REMOTES])
def test_registered_link_holds(name: str, inv_id: str, request: pytest.FixtureRequest) -> None:
    if (name, inv_id) in KNOWN:
        request.applymarker(pytest.mark.xfail(strict=True, reason=KNOWN[(name, inv_id)]))
    (row,) = run_invariants(AgentCommSubject(lambda: None, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
