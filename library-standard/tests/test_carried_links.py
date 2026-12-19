#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Carried state through the links and the inbox: it rides every hop whole, the door checks it, a link
that cannot hold it refuses the send."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.library.standard.lib.comm import receive_host as rh
from mas.library.standard.lib.comm.capabilities import (
    CAPABILITY_FLAGS,
    SECURITY_FLAGS,
    capability_set,
    read_capabilities,
)
from mas.library.standard.lib.comm.local_link import LocalLinkBase
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import bound_envelope, message_envelope
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.lib.comm.send_context import merge_send_context
from mas.library.standard.lib.stack.agent_comm import call_kwargs, to_envelope
from mas.library.standard.plugins.agentcomm import local_group
from mas.library.standard.plugins.agentcomm.local import LocalAgentComm
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.runtime.boundary.agentcomm.carried import CarriedRefusal, Receiver, Sender
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext, inbound_send
from mas.runtime.boundary.receive_api import Envelope
from mas.runtime.machines import spec
from mas.runtime.machines.carry import Carrier, declaration_of
from mas.testkit.mocks.carried_signing import HmacSigner, HmacVerifier

BUDGET = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml"
SLICE = {"budget.slice": 300}


KEY = b"planner-and-researcher"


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


def _host(carrier: Carrier | None, *, trusted: bool = True) -> tuple[ReceiveHost, list[str], Receiver | None]:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    seen: list[str] = []
    host.bind("researcher", "s1", lambda text: seen.append(text) or "done")
    receiver = None
    if carrier is not None:
        verifier = HmacVerifier({"planner-key": ("planner", KEY)})
        receiver = host.bind_carrier("researcher", carrier, verifier=verifier, algorithms=("HS256",), trusted=trusted)
    return host, seen, receiver


def _bag(receiver: Receiver, values: dict | None = None, *, message_id: str = "m1", signed: bool = True) -> dict:
    """The bag the planner's sending half makes for a negotiated profile."""
    sender = Sender("planner", HmacSigner("planner-key", KEY) if signed else None)
    offer = sender.offer(SLICE)
    profile = sender.settle(offer, receiver.accept_offer("planner", offer))
    return sender.prepare("researcher", values or SLICE, profile, message_id=message_id).to_bag()


# ---- the flag a link claims ----------------------------------------------------------------------------------------


def test_the_links_of_one_process_claim_carries_and_an_unknown_link_does_not() -> None:
    assert "carries" in CAPABILITY_FLAGS and "carries" in SECURITY_FLAGS
    assert LocalLinkBase().capabilities()["carries"] is True
    assert read_capabilities(LocalGroupAgentComm)["carries"] is True


# ---- the inbox door -----------------------------------------------------------------------------------------------


def test_the_door_takes_a_negotiated_signed_slice_for_the_table_and_the_turn_runs() -> None:
    carrier = _researcher()
    host, seen, receiver = _host(carrier, trusted=False)
    assert host.put(_env(carried=_bag(receiver))) == "done"
    assert seen == ["look into it"]
    assert carrier.machine.env(carrier.state)["held"] == 300


def test_the_door_refuses_what_was_not_negotiated_signed_or_owned_and_the_turn_does_not_run() -> None:
    carrier = _researcher()
    host, seen, receiver = _host(carrier, trusted=False)
    sender = Sender("planner", HmacSigner("planner-key", KEY))
    profile = sender.settle(
        sender.offer(SLICE),
        Receiver("x", receiver.declaration, None, True).accept_offer("planner", sender.offer(SLICE)),
    )
    unnegotiated = sender.prepare("researcher", SLICE, profile, message_id="u1").to_bag()
    with pytest.raises(CarriedRefusal) as raised:
        host.put(_env(carried=unnegotiated))
    assert raised.value.code == "carried.unnegotiated"
    bag = _bag(receiver, message_id="m2")
    with pytest.raises(CarriedRefusal) as raised:
        host.put(_env(id="2", carried={**bag, "budget.slice": 999}))  # changed after the seal
    assert raised.value.code == "carried.untrusted"
    host2, seen2, _ = _host(None)
    with pytest.raises(CarriedRefusal) as raised:
        host2.put(_env(carried=bag))
    assert raised.value.code == "carried.unknown_field"
    assert seen == [] and seen2 == []
    assert carrier.machine.env(carrier.state)["held"] == 0


def test_the_door_refuses_a_value_the_table_cannot_hold() -> None:
    host, seen, receiver = _host(_researcher())
    bag = _bag(receiver, {"budget.slice": 5000})
    with pytest.raises(CarriedRefusal) as raised:
        host.put(_env(carried=bag))
    assert raised.value.code == "carried.out_of_range"
    assert seen == []


def test_the_door_refuses_a_replay_and_leaves_a_message_with_nothing_carried_alone() -> None:
    carrier = _researcher()
    host, seen, receiver = _host(carrier)
    assert host.put(_env()) == "done" and seen == ["look into it"]
    bag = _bag(receiver, message_id="once")
    assert host.put(_env(id="2", carried=bag)) == "done"
    with pytest.raises(CarriedRefusal) as raised:
        host.put(_env(id="3", carried=bag))
    assert raised.value.code == "carried.untrusted"
    assert carrier.machine.env(carrier.state)["held"] == 300


def test_the_door_negotiation_of_an_agent_that_takes_no_carried_state_is_refused() -> None:
    host, _seen, _receiver = _host(None)
    with pytest.raises(CarriedRefusal, match="takes no carried state"):
        host.accept_offer("researcher", "planner", Sender("planner").offer(SLICE))
    assert host.carried_receiver("researcher") is None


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


# ---- negotiation through the links ---------------------------------------------------------------------------------


def test_a_link_that_claims_carries_must_claim_negotiate() -> None:
    from mas.library.standard.lib.comm.capabilities import capability_problems

    assert capability_problems(capability_set(carries=True, negotiate=True)) == []
    assert capability_problems(capability_set(unicast=True)) == []
    assert capability_problems(None) == []
    assert "without `negotiate`" in capability_problems(capability_set(carries=True))[0]
    assert read_capabilities(LocalGroupAgentComm)["negotiate"] is True
    assert LocalLinkBase().capabilities()["negotiate"] is True


async def test_the_group_link_negotiates_through_the_peers_receiver_or_inbox_and_refuses_without_one() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=lambda t, **_: "ok")
    b = LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=lambda t, **_: "ok")
    offer = Sender("a").offer(SLICE)
    with pytest.raises(CarriedRefusal, match="takes no carried state"):
        await a.anegotiate("b", "a", offer)
    carrier = _researcher()
    receiver = Receiver("acme/lab/mas/b", declaration_of([carrier.machine]), None, True)
    b.bind_receiver(receiver)
    profile = await a.anegotiate("b", "acme/lab/mas/a", offer)
    assert profile.names == ("budget.slice",) and receiver.profile_of("acme/lab/mas/a") == profile


async def test_the_group_link_negotiates_through_the_inbox_host_of_its_peer() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    fabric.host = host
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=lambda t, **_: "ok")
    LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=lambda t, **_: "ok")
    host.bind_carrier("b", _researcher())
    profile = await a.anegotiate("b", "acme/lab/mas/a", Sender("a").offer(SLICE))
    assert profile.names == ("budget.slice",)


async def test_the_stack_negotiates_through_its_bottom_link_and_refuses_when_that_has_no_way() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    link = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=lambda t, **_: "ok")
    peer = LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=lambda t, **_: "ok")
    peer.bind_receiver(Receiver("acme/lab/mas/b", declaration_of([_researcher().machine]), None, True))
    stack = StackAgentComm(layers=[link])
    offer = Sender("a").offer(SLICE)
    assert (await stack.anegotiate("b", "acme/lab/mas/a", offer)).names == ("budget.slice",)

    class Plain(LocalGroupAgentComm):
        anegotiate = None  # type: ignore[assignment]

    bare = StackAgentComm(layers=[Plain(name="acme/lab/mas/c", fabric=fabric, on_request=lambda t, **_: "ok")])
    with pytest.raises(CarriedRefusal, match="no way to negotiate"):
        await bare.anegotiate("b", "acme/lab/mas/c", offer)


async def test_the_local_link_negotiates_through_the_inbox_of_the_peer() -> None:
    host = ReceiveHost(SessionTurnMailbox(), open_sessions={"s1"})
    host.bind_carrier("researcher", _researcher())
    link = LocalAgentComm(lambda *_: "ok", agent_id="planner", session="s1", inbox_of=lambda _agent: host)
    profile = await link.anegotiate("researcher", "planner", Sender("planner").offer(SLICE))
    assert profile.names == ("budget.slice",)


async def test_an_offer_that_travelled_with_the_message_is_settled_before_the_door_reads_it() -> None:
    """A protocol with no exchange of its own (a message carries the offer): the inbound handler records the profile."""
    from mas.library.standard.lib.stack.agent_comm import turn_handler
    from mas.library.standard.lib.stack.envelope import Envelope as StackEnvelope
    from mas.runtime.boundary.agentcomm.carried import Offer

    carrier = _researcher()
    host, seen, receiver = _host(carrier, trusted=False)
    sender = Sender("planner", HmacSigner("planner-key", KEY))
    offer = sender.offer(SLICE)
    profile = sender.settle(offer, receiver.accept_offer("planner", offer))
    bag = sender.prepare("researcher", SLICE, profile, message_id="o1").to_bag()
    receiver._profiles.clear()  # the receiver has not been asked: the offer arrives with the message
    meta = {"sender": "planner", "session": "s1", "carried": bag, "carried_offer": Offer(offer.names, offer.alg)}
    handler = turn_handler(lambda *_: "unused", "researcher", host)
    assert await handler(StackEnvelope(payload="look into it", meta=meta)) == "done"
    assert carrier.machine.env(carrier.state)["held"] == 300 and seen == ["look into it"]


def test_a_link_says_whether_it_stays_in_one_process_and_an_unknown_one_says_nothing() -> None:
    from mas.library.standard.lib.comm.capabilities import declared_in_process

    assert declared_in_process("local") is True
    assert declared_in_process("local_group") is True
    assert declared_in_process("nonesuch") is None
    assert declared_in_process({"type": "a2a"}) is False
