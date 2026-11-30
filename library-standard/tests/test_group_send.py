#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A send to a group name is resolved when it happens: the sender's address policy picks the members."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.lib.comm_pattern import CommPatternError, build_pattern
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.system_tools.send import SendPlugin, SendTool

MEMBERS = ["w1", "w2", "w3"]


class _Abort(BaseException):
    """What nothing catches: it ends the group send at once."""


class _Workers:
    """A link whose peers answer after a per-member delay and record what reached them."""

    def __init__(
        self, delays: dict[str, float] | None = None, fail: set[str] | None = None, abort: set[str] | None = None
    ) -> None:
        self.delays, self.fail, self.abort = delays or {}, fail or set(), abort or set()
        self.received: list[str] = []
        self.cancelled: list[str] = []
        self.peak = {"now": 0, "max": 0}

    async def __call__(
        self, agent_id: str, task: str, correlation_id: int, caller_call_id: str, context_id: str
    ) -> str:
        self.received.append(agent_id)
        self.peak["now"] += 1
        self.peak["max"] = max(self.peak["max"], self.peak["now"])
        try:
            await asyncio.sleep(self.delays.get(agent_id, 0))
            if agent_id in self.fail:
                raise RuntimeError("down")
            if agent_id in self.abort:
                raise _Abort()
            return f"{agent_id}:{task}"
        except asyncio.CancelledError:
            self.cancelled.append(agent_id)
            raise
        finally:
            self.peak["now"] -= 1


def _tool(workers: _Workers) -> SendTool:
    return SendTool(comm=LocalAgentComm(workers))


def _ctx(
    address: Any = None,
    *,
    away: tuple[str, ...] = (),
    peers: list[str] | None = None,
    groups: dict[str, list[str]] | None = None,
) -> SimpleNamespace:
    communication: dict[str, Any] = {
        "peers": [{"id": m, **({"enabled": False} if m in away else {})} for m in (peers or MEMBERS)],
        "groups": groups or {"workers": MEMBERS},
    }
    if address is not None:
        communication["address"] = {"workers": address}
    manifest = {"metadata": {"name": "boss"}, "spec": {"communication": communication}}
    return SimpleNamespace(
        agent_id="boss",
        manifest=manifest,
        agent_comm=None,
        agent_comm_routes=None,
        delegation_peer_descriptions=None,
        send_peer_descriptions=None,
    )


async def test_a_send_to_a_group_without_a_policy_reaches_every_member_at_once() -> None:
    workers = _Workers(delays={m: 0.05 for m in MEMBERS})
    reply = await _tool(workers).asend("workers", "go", ctx=_ctx())
    assert sorted(workers.received) == MEMBERS
    assert reply.splitlines() == ["[w1] w1:go", "[w2] w2:go", "[w3] w3:go"]
    assert workers.peak["max"] == 3


async def test_a_member_that_fails_is_tagged_and_the_others_still_answer_in_group_order() -> None:
    workers = _Workers(delays={"w1": 0.05}, fail={"w2"})
    reply = await _tool(workers).asend("workers", "go", ctx=_ctx())
    lines = reply.splitlines()
    assert lines[0] == "[w1] w1:go" and lines[2] == "[w3] w3:go"
    assert lines[1].startswith("[w2] [send]") and "failed: down" in lines[1]


async def test_a_group_of_one_member_has_the_same_reply_format() -> None:
    workers = _Workers()
    ctx = _ctx(peers=["w1"], groups={"workers": ["w1"]})
    assert await _tool(workers).asend("workers", "go", ctx=ctx) == "[w1] w1:go"


async def test_round_robin_gives_each_send_to_one_member_in_turn() -> None:
    workers = _Workers()
    tool, ctx = _tool(workers), _ctx("round_robin")
    replies = [await tool.asend("workers", f"m{n}", ctx=ctx) for n in range(4)]
    assert workers.received == ["w1", "w2", "w3", "w1"]
    assert replies[0] == "[w1] w1:m0"


async def test_round_robin_goes_on_where_it_was_after_a_restore_and_starts_again_with_a_new_session() -> None:
    workers = _Workers()
    ctx = _ctx("round_robin")
    first = SendPlugin()
    tool = first.bind(None)  # type: ignore[arg-type]
    tool.configure(comm=LocalAgentComm(workers), routes=None, allowed_peers=None)
    await tool.asend("workers", "a", ctx=ctx)
    await tool.asend("workers", "b", ctx=ctx)
    snapshot = first.snapshot(tool)

    second = SendPlugin()
    resumed = second.bind(None)  # type: ignore[arg-type]
    resumed.configure(comm=LocalAgentComm(workers), routes=None, allowed_peers=None)
    second.restore(snapshot)
    await resumed.asend("workers", "c", ctx=ctx)
    assert workers.received == ["w1", "w2", "w3"]
    resumed.reset_session()
    await resumed.asend("workers", "d", ctx=ctx)
    assert workers.received[-1] == "w1"


async def test_cancelling_a_group_send_releases_every_send_still_waiting() -> None:
    # A message the inbox admitted keeps its turn to the end; the sender stops waiting and leaves no task behind.
    workers = _Workers(delays={m: 0.3 for m in MEMBERS})
    before = asyncio.all_tasks()
    task = asyncio.ensure_future(_tool(workers).asend("workers", "go", ctx=_ctx()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.6)  # the admitted turns finish on their own
    assert asyncio.all_tasks() - before == set()


async def test_an_error_that_ends_the_group_send_releases_the_sends_still_waiting() -> None:
    workers = _Workers(delays={"w1": 0.01, "w2": 0.3, "w3": 0.3}, abort={"w1"})
    before = asyncio.all_tasks()
    with pytest.raises(_Abort):
        await _tool(workers).asend("workers", "go", ctx=_ctx())
    await asyncio.sleep(0.6)
    assert asyncio.all_tasks() - before == set()


async def test_a_member_taken_away_or_not_a_peer_is_skipped() -> None:
    workers = _Workers()
    reply = await _tool(workers).asend("workers", "go", ctx=_ctx(away=("w2",)))
    assert sorted(workers.received) == ["w1", "w3"] and "[w2]" not in reply
    workers = _Workers()
    await _tool(workers).asend("workers", "go", ctx=_ctx(peers=["w1", "w3"]))
    assert sorted(workers.received) == ["w1", "w3"]
    empty = await _tool(workers).asend("workers", "go", ctx=_ctx(away=tuple(MEMBERS)))
    assert empty == "[send] group 'workers' has no available member"


async def test_a_name_that_is_a_peer_is_a_send_to_that_peer_not_to_a_group() -> None:
    workers = _Workers()
    ctx = _ctx(peers=[*MEMBERS, "workers"])
    assert await _tool(workers).asend("workers", "go", ctx=ctx) == "workers:go"
    assert workers.received == ["workers"]


async def test_an_address_policy_that_does_not_fit_is_a_reply_not_a_crash() -> None:
    workers = _Workers()
    for bad in (
        "sometimes",
        {"kind": "all", "seed": "x"},
        {"kind": "all", "params": [1]},
        {"kind": "all", "params": {"k": 1}},
    ):
        reply = await _tool(workers).asend("workers", "go", ctx=_ctx(bad))
        assert reply.startswith("[send] group 'workers':"), bad
    assert workers.received == []


@pytest.mark.parametrize(
    "bad", ["sometimes", "", {"kind": "all", "seed": True}, {"kind": "all", "params": "x"}, {"params": {}}, 3]
)
def test_building_a_pattern_raises_only_comm_pattern_error(bad: Any) -> None:
    with pytest.raises(CommPatternError):
        build_pattern(bad)
