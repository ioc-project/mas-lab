#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The carried-state contract alone: negotiation, the sealed packet, signing, freshness, typed refusals.

No protocol and no link: two halves, a hand-moved clock and an in-process signer. The kit (CS-1..8) runs on the same
halves in ``testkit``; these tests pin the details a kit run does not name."""

from __future__ import annotations

from dataclasses import replace

import pytest
from mas.runtime.boundary.agentcomm.carried import (
    CODES,
    PROOF_KEY,
    CarriedRefusal,
    Declaration,
    Field,
    KeyStore,
    Offer,
    Packet,
    Profile,
    Receiver,
    ReplayGuard,
    Sender,
    canonical,
    check_value,
    edge_signer,
    signing_input,
)
from mas.testkit.contracts.carried_state import run_invariants
from mas.testkit.mocks.carried_signing import HmacKeyStore, HmacSigner, HmacVerifier

SLICE = "budget.slice"
KEY = b"k"
DECL = Declaration(
    (Field(SLICE, "nat", max=1000), Field("badge.who", "symbol", values=("a", "b"), unverified=True)), ("HS256",)
)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def pair(*, trusted: bool = False, decl: Declaration = DECL, signer: bool = True):
    clock = Clock()
    verifier = HmacVerifier({"k1": ("planner", KEY)})
    sender = Sender("planner", HmacSigner("k1", KEY) if signer else None, clock=clock, ttl_s=10)
    receiver = Receiver("researcher", decl, verifier, trusted, clock)
    return sender, receiver, clock


def settle(sender: Sender, receiver: Receiver, names=(SLICE,)) -> Profile:
    offer = sender.offer(names)
    return sender.settle(offer, receiver.accept_offer("planner", offer))


def code_of(fn, *args, **kw) -> str:
    with pytest.raises(CarriedRefusal) as raised:
        fn(*args, **kw)
    return raised.value.code


def test_the_reference_halves_pass_the_kit() -> None:
    assert [row[2] for row in run_invariants()] == ["ok"] * 9


def test_a_refusal_has_a_typed_code_and_says_which_check() -> None:
    err = CarriedRefusal("carried.missing", "budget.slice: required")
    assert err.code == "carried.missing" and "budget.slice" in str(err)
    assert set(CODES) >= {"carried.unknown_field", "carried.out_of_range", "carried.untrusted", "carried.unsupported"}


def test_canonical_json_is_sorted_compact_and_refuses_what_it_cannot_serialise_one_way() -> None:
    assert canonical({"b": [1, "x"], "a": {"z": 1, "y": 2}}) == b'{"a":{"y":2,"z":1},"b":[1,"x"]}'
    with pytest.raises(ValueError, match="whole numbers"):
        canonical({"a": 1.5})
    with pytest.raises(ValueError, match="ASCII"):
        canonical({"é": 1})


def test_a_value_is_checked_against_its_type_and_bound() -> None:
    nat, sym = DECL.accepts
    assert check_value(nat, 1000) is None and "maximum" in check_value(nat, 1001)
    assert "whole number" in check_value(nat, True)
    assert check_value(sym, "a") is None and "not one of" in check_value(sym, "z")


def test_negotiation_settles_the_names_the_receiver_takes_and_records_the_profile() -> None:
    sender, receiver, _ = pair()
    offer = sender.offer([SLICE, "audit.who", SLICE])
    assert offer == Offer(("audit.who", SLICE), "HS256")
    accepted = receiver.accept_offer("planner", offer)
    assert accepted == Profile((SLICE,), "HS256", True) and receiver.profile_of("planner") == accepted
    assert code_of(sender.settle, offer, accepted) == "carried.unsupported"  # audit.who was needed and not accepted
    assert receiver.profile_of("nobody") is None


def test_negotiation_refuses_another_profile_and_an_algorithm_the_receiver_cannot_verify() -> None:
    sender, receiver, _ = pair()
    assert code_of(receiver.accept_offer, "planner", Offer((SLICE,), "HS256", "other/1")) == "carried.unsupported"
    assert code_of(receiver.accept_offer, "planner", Offer((SLICE,), "RS999")) == "carried.unsupported"
    assert (
        code_of(sender.settle, sender.offer([SLICE]), Profile((SLICE,), "HS256", True, "other/1"))
        == "carried.unsupported"
    )
    mute, receiver2, _ = pair(signer=False)
    offer = mute.offer([SLICE])
    assert code_of(mute.settle, offer, Profile((SLICE,), "HS256", True)) == "carried.unsupported"  # cannot make it
    wrong_alg = Sender("planner", HmacSigner("k1", KEY))
    assert code_of(wrong_alg.settle, offer, Profile((SLICE,), "EdDSA", True)) == "carried.unsupported"


def test_a_trusted_channel_needs_no_signature_but_a_required_one_still_does() -> None:
    sender, receiver, _ = pair(trusted=True, signer=False)
    profile = settle(sender, receiver)
    assert not profile.signed and profile.alg == ""
    packet = sender.prepare("researcher", {SLICE: 5}, profile, message_id="m1")
    assert packet.signature == "" and receiver.admit("planner", packet).verified
    strict, receiver2, _ = pair(trusted=True, decl=replace(DECL, signing_required=True))
    assert settle(strict, receiver2).signed


def test_an_unsigned_hop_carries_only_what_a_table_treats_as_unverified() -> None:
    sender, receiver, _ = pair(trusted=False, signer=False)
    # nothing here can be signed and the receiver wants signatures on an open hop: negotiation refuses
    assert code_of(receiver.accept_offer, "planner", sender.offer([SLICE])) == "carried.unsupported"
    open_decl = Declaration(DECL.accepts, ("HS256",), False)
    sender2, receiver2, _ = pair(trusted=False, decl=open_decl)
    profile = replace(settle(sender2, receiver2, ("badge.who",)), signed=False, alg="")
    receiver2._profiles["planner"] = profile  # the receiver, as the deployment says, takes an unsigned hop
    weak = Sender("planner", None, clock=Clock())
    ok = weak.prepare("researcher", {"badge.who": "a"}, profile, message_id="u1")
    ok = replace(ok, expires=ok.expires + 10**6)
    admitted = receiver2.admit("planner", ok)
    assert admitted.verified is False and admitted.fields == {"badge.who": "a"}
    profile2 = replace(profile, names=(SLICE,))
    receiver2._profiles["planner"] = profile2
    bad = replace(weak.prepare("researcher", {SLICE: 1}, profile2, message_id="u2"), expires=10**9)
    assert code_of(receiver2.admit, "planner", bad) == "carried.untrusted"


def test_the_packet_round_trips_through_a_carried_bag_and_a_bag_without_proof_is_refused() -> None:
    sender, receiver, _ = pair()
    packet = sender.prepare("researcher", {SLICE: 7}, settle(sender, receiver), message_id="m9", context_id="c1")
    bag = packet.to_bag()
    assert bag[SLICE] == 7 and PROOF_KEY in bag
    assert Packet.from_bag(bag) == packet
    for broken in ({SLICE: 7}, {SLICE: 7, PROOF_KEY: "not json"}, {SLICE: 7, PROOF_KEY: "[1]"}, {PROOF_KEY: "{}"}):
        assert code_of(Packet.from_bag, broken) == "carried.untrusted"


def test_the_signature_covers_fields_profile_ids_recipient_expiry_and_sender() -> None:
    sender, receiver, _ = pair()
    packet = sender.prepare("researcher", {SLICE: 7}, settle(sender, receiver), message_id="m1")
    base = signing_input(packet, "planner")
    for changed in (
        replace(packet, fields={SLICE: 8}),
        replace(packet, message_id="m2"),
        replace(packet, recipient="x"),
        replace(packet, expires=packet.expires + 1),
        replace(packet, context_id="other"),
        replace(packet, profile=Profile((SLICE,), "HS256", False)),
    ):
        assert signing_input(changed, "planner") != base
    assert signing_input(packet, "mallory") != base


def test_a_message_is_taken_once_within_its_expiry_and_the_guard_forgets_it_after() -> None:
    sender, receiver, clock = pair()
    profile = settle(sender, receiver)
    packet = sender.prepare("researcher", {SLICE: 1}, profile, message_id="once")
    receiver.admit("planner", packet)
    assert code_of(receiver.admit, "planner", packet) == "carried.untrusted"
    clock.now += 11
    assert code_of(receiver.admit, "planner", packet) == "carried.untrusted"  # expired now, not only replayed
    guard = ReplayGuard(clock)
    guard.take("a", "m", int(clock.now) + 5)
    assert not guard.fresh("a", "m")
    clock.now += 6
    assert guard.fresh("a", "m")


def test_a_refused_packet_changes_nothing_and_leaves_a_value_free_event() -> None:
    sender, receiver, _ = pair()
    packet = sender.prepare("researcher", {SLICE: 424242 % 1000}, settle(sender, receiver), message_id="a")
    bad = replace(packet, signature="AAAA")
    assert code_of(receiver.admit, "planner", bad) == "carried.untrusted"
    assert receiver.admit("planner", packet).verified  # the id was not burned by the refused copy
    assert [outcome for outcome, _ in receiver.events] == ["carried.untrusted", "admitted"]
    assert "242" not in repr(receiver.events)


def test_a_sender_will_not_write_a_name_the_profile_does_not_hold() -> None:
    sender, receiver, _ = pair()
    assert (
        code_of(sender.prepare, "researcher", {"badge.who": "a"}, settle(sender, receiver), message_id="x")
        == "carried.unsupported"
    )


def test_a_value_canonical_json_does_not_take_is_refused_typed_not_crashed() -> None:
    sender, receiver, _ = pair()
    packet = sender.prepare("researcher", {SLICE: 7}, settle(sender, receiver), message_id="f1")
    floaty = replace(packet, fields={SLICE: 7.5})
    assert code_of(receiver.admit, "planner", floaty) == "carried.untrusted"


# ---- the key store: a key reference is resolved at run time, and only when one is given ------------------------------


def test_an_edge_that_does_not_require_signing_needs_no_key_and_no_store() -> None:
    assert edge_signer(None, None) is None
    assert edge_signer(None, {"required": False, "key": "planner-signing"}) is None


def test_a_required_key_is_resolved_from_the_store_and_signs_for_the_edge() -> None:
    store = HmacKeyStore({"planner-signing": ("k1", KEY)})
    assert isinstance(store, KeyStore)
    sender = Sender.for_edge("planner", {"required": True, "key": "planner-signing"}, store, ttl_s=10)
    receiver = Receiver("researcher", DECL, HmacVerifier({"k1": ("planner", KEY)}), False, Clock())
    offer = sender.offer([SLICE])
    profile = sender.settle(offer, receiver.accept_offer("planner", offer))
    packet = sender.prepare("researcher", {SLICE: 7}, profile, message_id="m1")
    assert packet.kid == "k1" and receiver.admit("planner", packet).fields == {SLICE: 7}


@pytest.mark.parametrize(
    ("signing", "store", "why"),
    [
        ({"required": True}, HmacKeyStore({}), "names no key"),
        ({"required": True, "key": "planner-signing"}, None, "no key store was given"),
        ({"required": True, "key": "planner-signing"}, HmacKeyStore({"other": ("k", KEY)}), "does not hold it"),
    ],
)
def test_a_key_that_cannot_be_resolved_refuses_before_anything_leaves(signing, store, why) -> None:
    with pytest.raises(CarriedRefusal) as raised:
        Sender.for_edge("planner", signing, store)
    assert raised.value.code == "carried.key_missing" and why in raised.value.why


def test_a_refusal_names_the_key_reference_and_never_key_material() -> None:
    store = HmacKeyStore({"held": ("k9", b"s3cret-key-material")})
    with pytest.raises(CarriedRefusal) as raised:
        edge_signer(store, {"required": True, "key": "absent"})
    assert "`absent`" in str(raised.value) and "s3cret" not in str(raised.value)
