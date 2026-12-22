#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The carried-state conformance kit: CS-1 to CS-9, on the contract, for any implementation of it.

The kit speaks to the two halves of the contract (``mas.runtime.boundary.agentcomm.carried``): a ``Sender`` and a
``Receiver``. It knows no protocol: a binding (A2A or another) is checked by handing the kit the two halves it uses, so
the same eight properties hold for every binding. The subject is an object with two attributes, ``Sender`` and
``Receiver``, that build a half (the reference implementation is :class:`ReferenceSubject`). Time is moved by hand.

A broken implementation must turn its named invariant red: a receiver that delivers without negotiation, drops a field,
takes an unsigned, replayed, expired or mis-addressed message, delivers a field no table owns, or logs a value.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from mas.runtime.boundary.agentcomm.carried import (
    CarriedRefusal,
    Declaration,
    Field,
    Packet,
    Profile,
    Receiver,
    Sender,
)
from mas.testkit.contracts.base import make_registry, run_all
from mas.testkit.mocks.carried_signing import HmacSigner, HmacVerifier

INVARIANTS, invariant = make_registry()

SLICE = "budget.slice"
KEY = b"kit-key-planner"
FIELDS = (Field(SLICE, "nat", max=1000), Field("badge.holder", "symbol", values=("alice", "bob")))


class ReferenceSubject:
    """The halves the runtime ships."""

    Sender = Sender
    Receiver = Receiver


class World:
    """One planner talking to one researcher, a hand-moved clock, one key pair and what each half saw."""

    def __init__(self, subject: Any, *, trusted: bool = False, signing_required: bool = True, fields=FIELDS) -> None:
        self.now = 1_000.0
        self.signer = HmacSigner("planner-key", KEY)
        self.verifier = HmacVerifier({"planner-key": ("planner", KEY), "mallory-key": ("mallory", b"other")})
        self.sender = subject.Sender("planner", self.signer, clock=lambda: self.now, ttl_s=60)
        self.receiver = subject.Receiver(
            "researcher",
            Declaration(tuple(fields), ("HS256",), signing_required),
            self.verifier,
            trusted,
            lambda: self.now,
        )
        self.n = 0

    def settle(self, names: tuple[str, ...] = (SLICE,)) -> Profile:
        offer = self.sender.offer(names)
        return self.sender.settle(offer, self.receiver.accept_offer("planner", offer))

    def packet(self, values: dict | None = None, profile: Profile | None = None, **kw: Any) -> Packet:
        self.n += 1
        return self.sender.prepare(
            kw.pop("recipient", "researcher"),
            values if values is not None else {SLICE: 300},
            profile or self.settle(),
            message_id=kw.pop("message_id", f"m{self.n}"),
        )


def refused(code: str, fn: Any, *args: Any) -> None:
    try:
        fn(*args)
    except CarriedRefusal as exc:
        assert exc.code == code, f"refused with {exc.code}, expected {code}"
        return
    raise AssertionError(f"expected a refusal {code}, the message was taken")


@invariant(
    "CS-1", "A carried field is written only by the sending runtime from a table: a bag a caller wrote is refused."
)
def origin(subject: Any) -> None:
    w = World(subject)
    refused("carried.untrusted", Packet.from_bag, {SLICE: 300})  # a caller's fields with no proof of a sender
    packet = w.packet()
    forged = replace(packet, fields={SLICE: 999}, signature=packet.signature)  # fields changed after the seal
    refused("carried.untrusted", w.receiver.admit, "planner", forged)
    # the sender will not write a name that was not negotiated
    refused(
        "carried.unsupported",
        lambda: w.sender.prepare("researcher", {"badge.holder": "bob"}, w.settle(), message_id="x"),
    )


@invariant(
    "CS-2", "If a field cannot be negotiated, carried or verified, the message is refused, never delivered without it."
)
def fail_closed(subject: Any) -> None:
    w = World(subject)
    # nothing negotiated: a packet is not delivered
    other = World(subject)
    packet = other.packet()
    fresh = World(subject)
    refused("carried.unnegotiated", fresh.receiver.admit, "planner", packet)
    # the receiver does not accept a name the sender needs: the sender stops before anything leaves
    offer = w.sender.offer([SLICE, "audit.who"])
    refused("carried.unsupported", w.sender.settle, offer, w.receiver.accept_offer("planner", offer))
    # a delivered message holds every field it was sent with
    admitted = World(subject)
    two = admitted.settle((SLICE, "badge.holder"))
    got = admitted.receiver.admit("planner", admitted.packet({SLICE: 5, "badge.holder": "bob"}, two))
    assert dict(got.fields) == {SLICE: 5, "badge.holder": "bob"}, "a delivered message dropped a carried field"
    # a required field that is absent refuses the message
    req = World(subject, fields=(Field(SLICE, "nat", max=1000, required=True), FIELDS[1]))
    profile = req.settle((SLICE, "badge.holder"))
    refused("carried.missing", req.receiver.admit, "planner", req.packet({"badge.holder": "bob"}, profile))


@invariant("CS-3", "The negotiated profile is the strictest both sides allow, and is bound into every signature.")
def no_downgrade(subject: Any) -> None:
    w = World(subject)
    profile = w.settle()
    assert profile.signed, "a receiver that requires signing must settle a signed profile"
    packet = w.packet(profile=profile)
    weak = replace(packet, profile=Profile(profile.names, "", False), signature="", kid="")
    refused("carried.untrusted", w.receiver.admit, "planner", weak)  # an edited accept cannot weaken later messages
    nothing = World(subject)
    offer = nothing.sender.offer([SLICE])
    unsigned_offer = replace(offer, alg="")
    refused("carried.unsupported", nothing.receiver.accept_offer, "planner", unsigned_offer)


@invariant(
    "CS-4",
    "Off a trusted channel, a delivered field was signed by the authenticated sender for this recipient.",
)
def authentic(subject: Any) -> None:
    w = World(subject)
    good = w.packet()
    refused("carried.untrusted", w.receiver.admit, "planner", replace(good, signature=""))  # unsigned
    refused("carried.untrusted", w.receiver.admit, "planner", replace(good, signature="AAAA"))  # bad signature
    w.receiver.accept_offer("mallory", w.sender.offer([SLICE]))
    refused("carried.untrusted", w.receiver.admit, "mallory", good)  # signed by planner, sent by someone else
    liar = subject.Sender("planner", HmacSigner("mallory-key", b"other"), clock=lambda: w.now, ttl_s=60)
    forged = liar.prepare("researcher", {SLICE: 300}, w.settle(), message_id="forged")
    refused("carried.untrusted", w.receiver.admit, "planner", forged)  # a valid signature of another identity
    other = w.packet(recipient="someone-else")
    refused("carried.untrusted", w.receiver.admit, "planner", other)  # for another recipient
    assert w.receiver.admit("planner", good).verified, "a signed field was not marked verified"


@invariant("CS-5", "A message id is accepted at most once within its expiry, and an expired message is refused.")
def fresh(subject: Any) -> None:
    w = World(subject)
    packet = w.packet(message_id="once")
    w.receiver.admit("planner", packet)
    refused("carried.untrusted", w.receiver.admit, "planner", packet)  # replay
    late = w.packet(message_id="late")
    w.now += 61
    refused("carried.untrusted", w.receiver.admit, "planner", late)  # expired


@invariant(
    "CS-6",
    "Every delivered value is a declared symbol or a number within its maximum, and every name is owned by a table.",
)
def typed_and_owned(subject: Any) -> None:
    w = World(subject)
    profile = w.settle((SLICE, "badge.holder"))
    refused("carried.out_of_range", w.receiver.admit, "planner", w.packet({SLICE: 5000}, profile))
    refused("carried.out_of_range", w.receiver.admit, "planner", w.packet({"badge.holder": "eve"}, profile))
    refused("carried.out_of_range", w.receiver.admit, "planner", w.packet({SLICE: -1}, profile))
    inside = World(
        subject, trusted=True, signing_required=False
    )  # a trusted channel: the fields are checked, not signed
    p2 = inside.settle()
    stray = replace(inside.packet(profile=p2), fields={SLICE: 1, "audit.who": 1})
    refused("carried.unknown_field", inside.receiver.admit, "planner", stray)  # no table owns audit.who


@invariant(
    "CS-7", "A refusal costs the sender nothing: what a table sets aside is given back, and the total is constant."
)
def conserved(subject: Any) -> None:
    from mas.runtime.machines.carry import Carrier
    from mas.runtime.machines.spec import loads

    text = (
        "schema: machine/v1\nname: budget\nparams: [slice_size, slice]\ncheck_bound: 3\n"
        "external: {the host: [delegate, granted]}\n"
        "carries: {slice: {type: nat, max: 1000, on_send: delegate, from: sent, on_receive: granted}}\n"
        "vars: {held: {domain: nat, init: 0}, sent: {domain: nat, init: 0}}\nobserve: [held]\n"
        "inputs: {delegate: {}, granted: {}}\n"
        "rules:\n"
        "  - {input: delegate, guard: 'held >= slice_size', out: \"'grant'\",\n"
        "     set: {held: 'held - slice_size', sent: slice_size}}\n"
        "  - {input: delegate, guard: 'held < slice_size', out: \"'short'\", accepted: false}\n"
        "  - {input: granted, set: {held: 'held + slice'}, out: \"'received'\"}\n"
    )
    machine = loads(text)
    planner = Carrier(machine, slice_size=300)
    planner.state = machine.initial()[:0] + (1000, 0)
    researcher = Carrier(machine, slice=0)
    w = World(subject)
    sent = planner.outgoing()
    packet = w.sender.prepare("researcher", sent.carried, w.settle(), message_id="c1")
    refused("carried.untrusted", w.receiver.admit, "planner", replace(packet, signature="AAAA"))
    assert machine.env(planner.state)["held"] == 1000, "a refused message cost the sender its budget"
    admitted = w.receiver.admit("planner", packet)
    researcher.admit(admitted.fields)
    planner.commit(sent)
    total = machine.env(planner.state)["held"] + machine.env(researcher.state)["held"]
    assert total == 1000, f"the team total moved: {total}"


@invariant("CS-8", "Events name the field and the outcome, never a value.")
def value_free(subject: Any) -> None:
    w = World(subject)
    profile = w.settle()
    w.receiver.admit("planner", w.packet({SLICE: 987654 % 1000}, profile))
    try:
        w.receiver.admit("planner", w.packet({SLICE: 987654}, profile))
    except CarriedRefusal:
        pass
    text = repr(list(w.receiver.events))
    for secret in ("654", "987654"):
        assert secret not in text, "an event holds the value of a carried field"
    assert w.receiver.events, "the receiver recorded nothing"


@invariant(
    "CS-9",
    "A packet leaves a row at each hop that names the message's trace and cause and the digest of its signature, never "
    "a value: what a sender sealed is what the receiver admitted, so a chain of delegations can be followed.",
)
def chain_followed(subject: Any) -> None:
    from mas.runtime.boundary.agentcomm.protocol import bound_span, bound_trace

    w = World(subject)
    profile = w.settle()
    trace, cause = "9" * 32, "8" * 16
    with bound_trace(trace), bound_span(cause):
        packet = w.packet({SLICE: 987654 % 1000}, profile)
        w.receiver.admit("planner", packet)
    (sealed,), (admitted,) = w.sender.provenance, w.receiver.provenance
    assert sealed["signature"] and sealed["signature"] == admitted["signature"], "the receiver admitted another packet"
    for row in (sealed, admitted):
        assert row.get("trace_id") == trace and row.get("parent_span_id") == cause, f"a row lost its ids: {row}"
        assert "654" not in repr(row), "a row holds the value of a carried field"
    assert admitted["event"] == "admitted" and sealed["event"] == "sealed"


def run_invariants(subject: Any = None, only: list[str] | None = None):
    """``(id, statement, verdict, detail)`` for each invariant, on the reference halves unless a subject is given."""
    return run_all(INVARIANTS, subject or ReferenceSubject(), only)
