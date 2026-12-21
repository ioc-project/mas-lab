#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""State that travels between agents: a team budget, the planner hands a slice to the researcher.

The same ``budget`` table runs in both agents. The slice travels in the ``carried`` bag of the message, which only the
sending host sets: a planner that does not hold a slice cannot send one (one refusal), a link that cannot hold carried
state refuses the send, and a receiver that has no input for a field refuses the message. Nothing is dropped.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.runtime.contracts.agent_comm import SendContext, inbound_send
from mas.runtime.contracts.carried import CarriedRefusal, Packet, Receiver, Sender, check_value
from mas.runtime.contracts.receive_api import Envelope, split_fields
from mas.runtime.machines import spec
from mas.runtime.machines.carry import (
    Carrier,
    declaration_of,
    link_problems,
    owner_problems,
    require_carry,
    send_carried,
    sent_names,
)
from mas.testkit.mocks.carried_signing import HmacSigner, HmacVerifier

BUDGET = Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml"


def table() -> spec.Machine:
    return spec.load_file(BUDGET)


def agent(total: int = 0, slice_size: int = 300) -> Carrier:
    carrier = Carrier(table(), total=total, slice_size=slice_size)
    if total:
        carrier.state = carrier.machine.run(carrier.state, "fund", carrier.machine.params_for(total=total))[0]
    return carrier


def held(carrier: Carrier) -> int:
    return carrier.machine.env(carrier.state)["held"]


# ---- the table and what it carries ---------------------------------------------------------------------------------


def test_the_budget_table_keeps_its_properties_and_says_what_it_carries() -> None:
    from mas.runtime.machines.spec import check_properties

    machine = table()
    assert check_properties(machine) == []
    assert [(c.name, c.on_send, c.on_receive) for c in machine.carries] == [("slice", "delegate", "granted")]


def test_a_table_that_carries_a_field_it_cannot_send_or_take_is_refused() -> None:
    text = BUDGET.read_text()
    for old, new, why in (
        ("on_send: delegate", "on_send: ghost", "not an input"),
        ("from: sent", "from: nothing", "not a variable"),
        ("max: 1000", "max: 0", "says its max"),
        ("type: nat", "type: blob", "nat or symbol"),
    ):
        assert old in text
        assert any(why in p for p in spec.loads(text.replace(old, new)).problems()), (old, why)
    neither = text.replace("on_send: delegate, from: sent, on_receive: granted", "max: 5")
    assert any("must be sent" in p for p in spec.loads(neither).problems())


def test_a_field_taken_as_a_parameter_must_declare_it() -> None:
    text = (
        "schema: machine/v1\nname: m\ncheck_bound: 2\nexternal: {the host: [take]}\n"
        "carries: {x: {max: 5, on_receive: take}}\nvars: {n: {domain: nat, init: 0}}\nobserve: [n]\n"
        "inputs: {take: {}}\nrules: [{input: take, out: \"'ok'\"}]\n"
    )
    assert any("declare it in params" in p for p in spec.loads(text).problems())


def test_a_symbol_must_say_its_values() -> None:
    text = BUDGET.read_text().replace("type: nat, max: 1000", "type: symbol")
    assert any("says its values" in p for p in spec.loads(text).problems())


# ---- the carrier: send, take, refuse -------------------------------------------------------------------------------


def test_a_slice_leaves_with_the_message_and_the_budget_goes_down() -> None:
    planner = agent(total=1000)
    sent = planner.outgoing()
    assert sent.carried == {"budget.slice": 300}
    assert held(planner) == 1000  # taken only when the link took the message
    planner.commit(sent)
    assert held(planner) == 700


def test_a_slice_that_arrives_is_added_to_what_the_researcher_holds() -> None:
    researcher = agent()
    assert researcher.admit({"budget.slice": 300}) == ["received"]
    assert held(researcher) == 300


def test_a_planner_that_holds_less_than_a_slice_refuses_to_send_it() -> None:
    planner = agent(total=200)
    with pytest.raises(CarriedRefusal, match="refuses to send"):
        planner.outgoing()
    assert held(planner) == 200


def test_a_value_over_the_maximum_or_of_the_wrong_type_does_not_travel() -> None:
    carry = table().carries[0]
    assert check_value(carry, 1000) is None
    assert "over the maximum" in check_value(carry, 1001)
    assert "whole number" in check_value(carry, -1)
    assert "whole number" in check_value(carry, True)
    assert "whole number" in check_value(carry, "300")
    symbol = replace(carry, type="symbol", values=("a", "b"))
    assert check_value(symbol, "a") is None and "not one of" in check_value(symbol, "c")
    huge = agent(total=2000, slice_size=1001)
    with pytest.raises(CarriedRefusal, match="over the maximum"):
        huge.outgoing()


def test_a_receiver_refuses_what_it_has_no_input_for_or_what_is_out_of_range_and_changes_nothing() -> None:
    researcher = agent()
    for bad, why in (
        ({"budget.slice": 300, "budget.other": 1}, "no input that takes it"),
        ({"budget.slice": 5000}, "over the maximum"),
        ({"budget.slice": "lots"}, "whole number"),
        ({"other.slice": 1, "budget.x": 1}, "no input that takes it"),
    ):
        with pytest.raises(CarriedRefusal, match=why):
            researcher.admit(bad)
    with pytest.raises(CarriedRefusal, match="does not carry it"):
        researcher.admit({})
    assert held(researcher) == 0
    assert researcher.admit({"someone_else.slice": 1} | {"budget.slice": 10}) == ["received"]


def test_a_receiver_whose_table_says_no_refuses() -> None:
    text = BUDGET.read_text().replace("held + slice <= bound and received + slice <= bound", "held + slice <= bound")
    researcher = Carrier(spec.loads(text), slice=10)
    researcher.state = researcher.machine.run(researcher.state, "fund", researcher.machine.params_for(total=0))[0]
    assert researcher.admit({"budget.slice": 10}) == ["received"]


def test_a_carrier_needs_a_machine_that_carries() -> None:
    with pytest.raises(ValueError, match="carries nothing"):
        Carrier(spec.load("lock"))


def test_a_symbol_is_given_to_the_step_by_its_position() -> None:
    text = (
        "schema: machine/v1\nname: badge\nparams: [kind]\ncheck_bound: 2\nexternal: {the host: [shown]}\n"
        "carries: {kind: {type: symbol, values: [guest, staff], on_receive: shown}}\n"
        "vars: {seen: {domain: nat, init: 0}}\nobserve: [seen]\n"
        "inputs: {shown: {}}\n"
        "rules: [{input: shown, set: {seen: 'kind + 1'}, out: \"'ok'\"}]\n"
    )
    carrier = Carrier(spec.loads(text))
    carrier.admit({"badge.kind": "staff"})
    assert carrier.machine.env(carrier.state)["seen"] == 2


# ---- on the envelope and through a link ---------------------------------------------------------------------------


def test_a_caller_cannot_write_the_carried_bag_through_fields() -> None:
    kept, ignored = split_fields({"carried": "x", "intent": "task"})
    assert kept == {"intent": "task"} and ignored == ("carried",)


def test_an_envelope_keeps_its_carried_bag_read_only() -> None:
    env = Envelope("1", "s", "a", "b", 0.0, "hi", carried={"budget.slice": 3})
    assert env.carried["budget.slice"] == 3
    with pytest.raises(TypeError):
        env.carried["budget.slice"] = 4  # type: ignore[index]


def test_a_send_context_keeps_the_carried_bag_through_copy_and_pickle() -> None:
    import copy
    import pickle

    ctx = SendContext(carried={"budget.slice": 3}, service="x")
    assert copy.deepcopy(ctx).carried == {"budget.slice": 3} and copy.deepcopy(ctx).service == "x"
    assert pickle.loads(pickle.dumps(ctx)).carried == {"budget.slice": 3}


def test_a_link_must_claim_carries_and_negotiate_or_the_send_is_refused() -> None:
    both = {"carries": True, "negotiate": True}
    require_carry(both, {"budget.slice": 1})
    require_carry(None, {})
    for caps, missing in (
        ({"carries": False, "negotiate": True}, "`carries`"),
        ({"carries": True, "negotiate": False}, "`negotiate`"),
        (None, "`carries` and `negotiate`"),
    ):
        with pytest.raises(CarriedRefusal, match=missing) as raised:
            require_carry(caps, {"budget.slice": 1}, "researcher")
        assert raised.value.code == "carried.unsupported"


KEY = b"planner-and-researcher"


def halves(planner_id: str = "planner", researcher_id: str = "researcher", *, trusted: bool = True):
    """The planner's sending half and the researcher's receiving half over one shared test key."""
    signer = HmacSigner("planner-key", KEY)
    verifier = HmacVerifier({"planner-key": (planner_id, KEY)})
    sender = Sender(planner_id, signer)
    receiver = Receiver(researcher_id, declaration_of([table()], algorithms=("HS256",)), verifier, trusted)
    return sender, receiver


async def test_the_planner_sends_one_slice_to_the_researcher_over_a_local_link() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    seen: list[dict] = []
    researcher_budget = agent()
    sender, receiver = halves()

    def researcher_handles(task: str, **_kw) -> str:
        record = inbound_send()
        assert record is not None
        seen.append(dict(record.carried))
        admitted = receiver.admit("acme/lab/mas/planner", Packet.from_bag(record.carried))
        researcher_budget.admit(admitted.fields)
        return "researched"

    planner_link = LocalGroupAgentComm(name="acme/lab/mas/planner", fabric=fabric, on_request=lambda t, **_: "ok")
    researcher_link = LocalGroupAgentComm(name="acme/lab/mas/researcher", fabric=fabric, on_request=researcher_handles)
    researcher_link.bind_receiver(receiver)
    sender.agent_id = "acme/lab/mas/planner"
    receiver.agent_id = "acme/lab/mas/researcher"
    planner = agent(total=1000)
    reply = await send_carried(planner, planner_link, "acme/lab/mas/researcher", "look into it", sender=sender)
    assert reply == "researched"
    assert list(seen[0]) == ["budget.slice", "@proof"] and seen[0]["budget.slice"] == 300
    assert (held(planner), held(researcher_budget)) == (700, 300)  # nothing created, nothing lost: 1000 in all


async def test_a_send_the_table_refuses_never_leaves_and_the_budget_is_unchanged() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    calls: list[str] = []
    planner_link = LocalGroupAgentComm(name="acme/lab/mas/planner", fabric=fabric, on_request=lambda t, **_: "ok")
    LocalGroupAgentComm(name="acme/lab/mas/researcher", fabric=fabric, on_request=lambda t, **_: calls.append(t) or "x")
    planner = agent(total=200)
    sender, _ = halves()
    with pytest.raises(CarriedRefusal, match="refuses to send") as raised:
        await send_carried(planner, planner_link, "acme/lab/mas/researcher", "look into it", sender=sender)
    assert raised.value.code == "carried.rejected"
    assert calls == [] and held(planner) == 200


async def test_a_receiver_that_refuses_after_the_negotiation_leaves_the_planner_budget_as_it_was() -> None:
    fabric = LocalGroupFabric(seed=1, deterministic=True)
    sender, receiver = halves()
    sender.agent_id, receiver.agent_id = "acme/lab/mas/planner", "acme/lab/mas/researcher"

    def refuses(task: str, **_kw) -> str:
        record = inbound_send()
        assert record is not None
        receiver.admit("acme/lab/mas/planner", Packet.from_bag({**record.carried, "budget.slice": 999}))  # tampered
        return "unreachable"

    planner_link = LocalGroupAgentComm(name="acme/lab/mas/planner", fabric=fabric, on_request=lambda t, **_: "ok")
    peer = LocalGroupAgentComm(name="acme/lab/mas/researcher", fabric=fabric, on_request=refuses)
    peer.bind_receiver(receiver)
    receiver.trusted = False
    planner = agent(total=1000)
    with pytest.raises(CarriedRefusal, match="not the one negotiated|not signed|not the sender|signature"):
        await send_carried(planner, planner_link, "acme/lab/mas/researcher", "hi", sender=sender)
    assert held(planner) == 1000


async def test_a_link_that_cannot_negotiate_or_carry_refuses_before_anything_leaves() -> None:
    class Closed:
        def capabilities(self) -> dict[str, bool]:
            return {"carries": False}

        async def asend(self, *_a, **_k) -> str:  # pragma: no cover - never reached
            raise AssertionError("nothing may leave")

    class CarriesBlind:
        def capabilities(self) -> dict[str, bool]:
            return {"carries": True, "negotiate": True}

        async def asend(self, *_a, **_k) -> str:  # pragma: no cover - never reached
            raise AssertionError("nothing may leave")

    sender, _ = halves()
    planner = agent(total=1000)
    with pytest.raises(CarriedRefusal, match="cannot carry"):
        await send_carried(planner, Closed(), "researcher", "hi", sender=sender)
    with pytest.raises(CarriedRefusal, match="no way to negotiate"):  # claims it, has no anegotiate
        await send_carried(planner, CarriesBlind(), "researcher", "hi", sender=sender)
    assert held(planner) == 1000


async def test_a_link_that_takes_a_context_keeps_the_callers_other_fields() -> None:
    sender, receiver = halves()

    class Open:
        def __init__(self) -> None:
            self.got: SendContext | None = None

        def capabilities(self) -> dict[str, bool]:
            return {"carries": True, "negotiate": True}

        async def anegotiate(self, target: str, who: str, offer):
            return receiver.accept_offer(who, offer)

        async def asend(self, target: str, task: str, *, context: SendContext) -> str:
            self.got = context
            return "ok"

    link = Open()
    planner = agent(total=1000)
    await send_carried(
        planner, link, "researcher", "hi", sender=sender, context=SendContext(intent="task", fields={"intent": "task"})
    )
    assert link.got is not None and link.got.intent == "task" and link.got.carried["budget.slice"] == 300
    assert Packet.from_bag(link.got.carried).profile.names == ("budget.slice",)


# ---- verify time -------------------------------------------------------------------------------------------------


def _edge_problems(sender: Any, receiver: Any, caps: Any, edge: str) -> list[str]:
    return link_problems(caps, sent_names(sender), edge) + owner_problems(sender, receiver, edge)


def test_an_edge_that_cannot_hold_what_a_table_sends_is_refused_before_anything_runs() -> None:
    machine = table()
    assert _edge_problems([machine], [machine], {"carries": True, "negotiate": True}, "planner -> researcher") == []
    assert "does not claim `carries`" in _edge_problems([machine], [machine], {"carries": False}, "p -> r")[0]
    assert "does not claim `carries`" in _edge_problems([machine], [machine], None, "p -> r")[0]
    assert (
        "no table of the receiver takes it"
        in _edge_problems([machine], [], {"carries": True, "negotiate": True}, "p -> r")[0]
    )
    smaller = spec.loads(BUDGET.read_text().replace("max: 1000", "max: 10"))
    assert (
        "takes at most 10"
        in _edge_problems([machine], {"budget": smaller}, {"carries": True, "negotiate": True}, "p -> r")[0]
    )
    other = spec.loads(BUDGET.read_text().replace("type: nat, max: 1000", "type: symbol, values: [a, b]"))
    assert (
        "is a nat here and a symbol there"
        in _edge_problems([machine], [other], {"carries": True, "negotiate": True}, "p -> r")[0]
    )
    sym_a = spec.loads(BUDGET.read_text().replace("type: nat, max: 1000", "type: symbol, values: [a, b]"))
    sym_b = spec.loads(BUDGET.read_text().replace("type: nat, max: 1000", "type: symbol, values: [a]"))
    assert "does not take" in _edge_problems([sym_a], [sym_b], {"carries": True, "negotiate": True}, "p -> r")[0]
