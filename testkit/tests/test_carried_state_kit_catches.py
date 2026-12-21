#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The carried-state kit is mutation-tested: each broken receiver turns its invariant red; the reference passes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.runtime.boundary.agentcomm.carried import (
    UNKNOWN_FIELD,
    UNNEGOTIATED,
    UNTRUSTED,
    Admitted,
    CarriedRefusal,
    Packet,
    Profile,
    Receiver,
    Sender,
    check_value,
    signing_input,
)
from mas.testkit.contracts.carried_state import INVARIANTS, run_invariants


def verdicts(subject: Any = None) -> dict[str, str]:
    return {row[0]: row[2] for row in run_invariants(subject)}


class Subject:
    def __init__(self, receiver: type, sender: type = Sender) -> None:
        self.Receiver, self.Sender = receiver, sender


@dataclass
class Loose(Receiver):
    """A receiver with named checks switched off (``skip``), written out so each mutant is one line."""

    skip: tuple[str, ...] = field(default=())

    def _admit(self, sender: str, packet: Packet) -> Admitted:
        skip = type(self).SKIP
        profile = self._profiles.get(sender)
        if profile is None:
            if "negotiation" not in skip:
                raise CarriedRefusal(UNNEGOTIATED, "nothing was negotiated")
            profile = packet.profile
        if packet.profile != profile and "profile" not in skip:
            raise CarriedRefusal(UNTRUSTED, "profile")
        if packet.recipient != self.agent_id and "recipient" not in skip:
            raise CarriedRefusal(UNTRUSTED, "recipient")
        if self.clock() > packet.expires and "expiry" not in skip:
            raise CarriedRefusal(UNTRUSTED, "expired")
        if "replay" not in skip and not self._guard.fresh(sender, packet.message_id):
            raise CarriedRefusal(UNTRUSTED, "replay")
        declared = {f.name: f for f in self.declaration.accepts}
        verified = True
        if "identity" in skip and profile.signed:  # a valid signature of anyone is taken as the sender's
            who = self.verifier.verify(packet.kid, profile.alg, signing_input(packet, sender), packet.signature)
            if who is None:
                raise CarriedRefusal(UNTRUSTED, "signature")
        elif "signature" not in skip:
            verified = self._origin(sender, packet, profile, declared)
        for name, value in packet.fields.items():
            if (name not in declared or name not in profile.names) and "owner" not in skip:
                raise CarriedRefusal(UNKNOWN_FIELD, name)
            if name in declared and "types" not in skip and check_value(declared[name], value):
                raise CarriedRefusal("carried.out_of_range", name)
        gone = sorted(n for n, f in declared.items() if f.required and n not in packet.fields)
        if gone:
            raise CarriedRefusal("carried.missing", gone[0])
        self._guard.take(sender, packet.message_id, packet.expires)
        fields = dict(packet.fields)
        if "drop" in skip and fields:
            fields.pop(sorted(fields)[-1])
        return Admitted(fields, verified, sender)


def mutant(*skip: str, **attrs: Any) -> type:
    return type("Mutant", (Loose,), {"SKIP": skip, **attrs})


def test_the_reference_halves_pass_every_invariant() -> None:
    assert verdicts() == {inv: "ok" for inv in INVARIANTS}
    assert sorted(INVARIANTS) == [f"CS-{n}" for n in range(1, 10)]


def test_a_loose_receiver_with_nothing_switched_off_still_passes() -> None:
    assert verdicts(Subject(mutant())) == {inv: "ok" for inv in INVARIANTS}


@pytest.mark.parametrize(
    "name,receiver,expected",
    [
        ("delivers without negotiation", mutant("negotiation"), "CS-2"),
        ("drops a field", mutant("drop"), "CS-2"),
        ("accepts an unsigned message", mutant("signature"), "CS-4"),
        ("accepts a message for another recipient", mutant("recipient"), "CS-4"),
        ("accepts a replay", mutant("replay"), "CS-5"),
        ("accepts an expired message", mutant("expiry"), "CS-5"),
        ("delivers a field no table owns", mutant("owner"), "CS-6"),
        ("takes a value out of range", mutant("types"), "CS-6"),
    ],
)
def test_a_broken_receiver_turns_its_invariant_red(name: str, receiver: type, expected: str) -> None:
    assert verdicts(Subject(receiver))[expected] in ("fail", "error"), name


def test_a_receiver_that_takes_a_valid_signature_of_anyone_fails_authentic() -> None:
    assert verdicts(Subject(mutant("identity")))["CS-4"] in ("fail", "error")


def test_a_receiver_that_settles_an_unsigned_profile_when_the_offer_is_unsigned_fails_no_downgrade() -> None:
    class Downgrades(Receiver):
        def accept_offer(self, sender, offer):
            if not offer.alg:
                profile = Profile(tuple(sorted(offer.names)), "", False)
                self._profiles[sender] = profile
                return profile
            return super().accept_offer(sender, offer)

    assert verdicts(Subject(Downgrades))["CS-3"] in ("fail", "error")


def test_a_receiver_that_logs_the_value_fails_value_free() -> None:
    class Chatty(Receiver):
        def admit(self, sender, packet):
            admitted = super().admit(sender, packet)
            self.events.append(("value", tuple(f"{k}={v}" for k, v in packet.fields.items())))
            return admitted

    assert verdicts(Subject(Chatty))["CS-8"] in ("fail", "error")


def test_a_receiver_that_leaves_no_row_for_the_chain_fails_chain_followed() -> None:
    class Silent(Receiver):
        def admit(self, sender, packet):
            admitted = super().admit(sender, packet)
            self.provenance.clear()
            return admitted

    class Forgetful(Receiver):
        def admit(self, sender, packet):
            admitted = super().admit(sender, packet)
            self.provenance[:] = [{k: v for k, v in row.items() if k != "parent_span_id"} for row in self.provenance]
            return admitted

    assert verdicts(Subject(Silent))["CS-9"] in ("fail", "error")
    assert verdicts(Subject(Forgetful))["CS-9"] in ("fail", "error")
