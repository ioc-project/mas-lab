#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Carried state through the links and the inbox: it rides every hop whole, the door checks it, a link
that cannot hold it refuses the send."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.standard.lib.comm import receive_host as rh
from mas.library.standard.lib.comm.capabilities import CAPABILITY_FLAGS, SECURITY_FLAGS, read_capabilities
from mas.library.standard.lib.comm.local_link import LocalLinkBase
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import bound_envelope, message_envelope
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.lib.comm.send_context import merge_send_context
from mas.library.standard.lib.stack.agent_comm import call_kwargs, to_envelope
from mas.library.standard.plugins.agentcomm import local_group
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext, inbound_send
from mas.runtime.boundary.receive_api import Envelope
from mas.runtime.machines import spec
from mas.runtime.machines.carry import Carrier

BUDGET = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml"
SLICE = {"budget.slice": 300}


def _researcher() -> Carrier:
    return Carrier(spec.load_file(BUDGET), slice=0)


def _env(**kw: object) -> Envelope:
    values: dict[str, object] = {
        "id": "1",
        "session": "s1",
        "sender": "planner",
        "recipient": "researcher",
        "sent_at": 1.0,
        "body": "look into it",
    }
    return Envelope(**{**values, **kw})  # type: ignore[arg-type]


def _host(carrier: Carrier | None) -> tuple[ReceiveHost, list[str]]:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    seen: list[str] = []
    host.bind("researcher", "s1", lambda text: seen.append(text) or "done")
    if carrier is not None:
        host.bind_carrier("researcher", carrier)
    return host, seen


# ---- the flag a link claims ----------------------------------------------------------------------------------------


def test_the_links_of_one_process_claim_carries_and_an_unknown_link_does_not() -> None:
    assert "carries" in CAPABILITY_FLAGS and "carries" in SECURITY_FLAGS
    assert LocalLinkBase().capabilities()["carries"] is True
    assert read_capabilities(LocalGroupAgentComm)["carries"] is True


# ---- the inbox door -----------------------------------------------------------------------------------------------


def test_the_door_takes_a_slice_for_the_table_and_the_turn_runs() -> None:
    carrier = _researcher()
    host, seen = _host(carrier)
    assert host.put(_env(carried=SLICE)) == "done"
    assert seen == ["look into it"]
    assert carrier.machine.env(carrier.state)["held"] == 300


def test_the_door_refuses_a_field_no_table_takes_and_the_turn_does_not_run() -> None:
    carrier = _researcher()
    host, seen = _host(carrier)
    with pytest.raises(AgentCommError, match="no table of researcher takes it"):
        host.put(_env(carried={"budget.slice": 300, "audit.who": 1}))
    host2, seen2 = _host(None)
    with pytest.raises(AgentCommError, match="no table of researcher takes it"):
        host2.put(_env(carried=SLICE))
    assert seen == [] and seen2 == []
    assert carrier.machine.env(carrier.state)["held"] == 0


def test_the_door_refuses_a_value_the_table_cannot_hold() -> None:
    host, seen = _host(_researcher())
    with pytest.raises(AgentCommError, match="carried state refused: budget.slice: 5000 is over the maximum"):
        host.put(_env(carried={"budget.slice": 5000}))
    assert seen == []


def test_the_door_leaves_a_message_with_nothing_carried_alone_and_skips_tables_it_does_not_name() -> None:
    carrier = _researcher()
    host, seen = _host(carrier)
    assert host.put(_env()) == "done" and seen == ["look into it"]
    other = Carrier(spec.loads(BUDGET.read_text().replace("name: budget", "name: audit")), slice=0)
    host.bind_carrier("researcher", other)
    assert host.put(_env(id="2", carried=SLICE)) == "done"
    assert other.machine.env(other.state)["held"] == 0  # the audit table has no field in this message


# ---- the bag rides every hop whole ----------------------------------------------------------------------------------


def test_the_bag_is_kept_by_message_envelope_send_context_and_bound_inbound() -> None:
    env, _ = message_envelope(sender="a", recipient="b", body="x", carried=SLICE)
    assert env.carried == SLICE
    ctx = SendContext(carried=SLICE)
    assert merge_send_context(None, ctx).carried == SLICE
    assert merge_send_context(None, None).carried == {}
    with_bound = bound_envelope(env)
    with with_bound as record:
        assert record.carried == SLICE and inbound_send() is record


def test_the_bag_survives_a_checkpoint_of_the_group_link_and_of_the_inbox() -> None:
    env = _env(carried=SLICE)
    assert local_group._from_wire(json.loads(json.dumps(local_group._to_wire(env)))) == env
    assert rh._from_wire(json.loads(json.dumps(rh._wire(env)))) == env
    old = local_group._to_wire(env)
    del old["carried"]  # a checkpoint written before the bag existed
    assert local_group._from_wire(old).carried == {}
    assert rh._from_wire({"id": "1"}).carried == {}


def test_the_stack_envelope_carries_the_bag_in_and_out() -> None:
    env = to_envelope("researcher", "hi", context=SendContext(carried=SLICE))
    assert env.meta["carried"] == SLICE
    assert call_kwargs(env)["context"].carried == SLICE


async def test_the_bag_reaches_the_peer_of_a_local_group_and_its_inbox() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    got: list[dict] = []

    def handle(task: str, **_kw: object) -> str:
        record = inbound_send()
        assert record is not None
        got.append(dict(record.carried))
        return "ok"

    planner = LocalGroupAgentComm(name="acme/lab/mas/planner", fabric=fabric, on_request=lambda t, **_: "ok")
    LocalGroupAgentComm(name="acme/lab/mas/researcher", fabric=fabric, on_request=handle)
    await planner.asend("researcher", "hi", context=SendContext(carried=SLICE))
    assert got == [SLICE]


async def test_a_stack_whose_link_does_not_claim_carries_refuses_the_send() -> None:
    class Plain(LocalGroupAgentComm):
        CAPABILITIES = {**LocalGroupAgentComm.CAPABILITIES, "carries": False}

    fabric = LocalGroupFabric(seed=1, deterministic=True)
    LocalGroupAgentComm(name="acme/lab/mas/researcher", fabric=fabric, on_request=lambda t, **_: "ok")
    good = StackAgentComm(
        layers=[LocalGroupAgentComm(name="acme/lab/mas/p1", fabric=fabric, on_request=lambda t, **_: "ok")]
    )
    assert (await good.asend("researcher", "hi", context=SendContext(carried=SLICE))) == "ok"
    bad = StackAgentComm(layers=[Plain(name="acme/lab/mas/p2", fabric=fabric, on_request=lambda t, **_: "ok")])
    with pytest.raises(AgentCommError, match="cannot carry"):
        await bad.asend("researcher", "hi", context=SendContext(carried=SLICE))
    assert (await bad.asend("researcher", "hi")) == "ok"  # nothing carried: nothing to refuse


def test_a_message_that_carries_nothing_is_written_exactly_as_before() -> None:
    # kills: the opt-in feature changing what an existing deployment writes (checkpoints, wires, logs)
    plain = _env()
    assert "carried" not in local_group._to_wire(plain)
    assert "carried" not in rh._wire(plain)
    assert local_group._from_wire(local_group._to_wire(plain)) == plain
    assert rh._from_wire(rh._wire(plain)) == plain
