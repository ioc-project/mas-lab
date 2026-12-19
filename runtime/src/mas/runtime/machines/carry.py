#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""State that travels between agents: a table of one agent sends a value to a table of another.

A machine says what it carries (``carries:``: a field, its type and maximum, the input that sends it, the input that
takes it). A :class:`Carrier` holds one such machine in an agent. When a message leaves, :meth:`Carrier.outgoing` steps
the table and returns the ``carried`` bag the host stamps on the envelope (``<machine>.<field>``); when a message
arrives, :meth:`Carrier.admit` checks the bag against what the table declared and steps the table with it. Nothing is
sent without its carried state and nothing carried is ignored: a table that refuses to send, a field the receiver
has no input for, a value outside its type, each refuses the message (:class:`CarryRefused`).

The bag holds only numbers and symbols the table declared: never text, so a model cannot write into it, and an event
shows only the name and the value.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from mas.runtime.boundary.agentcomm.carried import (
    MISSING,
    OUT_OF_RANGE,
    REJECTED,
    UNKNOWN_FIELD,
    UNSUPPORTED,
    CarriedRefusal,
    Declaration,
    Field,
    Sender,
    check_value,
)
from mas.runtime.boundary.agentcomm.protocol import SendContext
from mas.runtime.machines.spec import Carry, Machine

CarryRefused = CarriedRefusal  # the one typed refusal of the contract; kept under its old name


def carried_name(machine: Machine, carry: Carry) -> str:
    return f"{machine.name}.{carry.name}"


@dataclass(frozen=True)
class Outgoing:
    carried: dict[str, str | int]
    state: tuple


class Carrier:
    """One machine of an agent that sends or takes carried state, with its state and its parameters."""

    def __init__(self, machine: Machine, **params: Any) -> None:
        if not machine.carries:
            raise ValueError(f"{machine.name} carries nothing: it has no `carries:`")
        self.machine = machine
        self.params = params
        self.state = machine.initial()

    def outgoing(self) -> Outgoing:
        """Step the table for the message that is leaving: what it carries and the state it would be in. The state is
        taken only by :meth:`commit`, after the link took the message, so a message that is refused costs nothing."""
        carried: dict[str, str | int] = {}
        state = self.state
        for carry in self.machine.carries:
            if not carry.on_send:
                continue
            nxt, out, accepted = self.machine.run(state, carry.on_send, self.machine.params_for(**self.params))
            if not accepted:
                raise CarriedRefusal(
                    REJECTED, f"{carried_name(self.machine, carry)}: the table refuses to send it ({out})"
                )
            value = self.machine.env(nxt)[carry.source or carry.name]
            bad = check_value(carry, value)
            if bad:
                raise CarriedRefusal(OUT_OF_RANGE, f"{carried_name(self.machine, carry)}: {bad}")
            carried[carried_name(self.machine, carry)] = value
            state = nxt
        return Outgoing(carried, state)

    def commit(self, sent: Outgoing) -> None:
        """The link took the message: the table is in the state the send left it in."""
        self.state = sent.state

    def admit(self, carried: Mapping[str, Any]) -> list[str]:
        """Take the carried state of an arriving message: every field of this machine is checked first (a name the
        table has no input for, a value outside its type, a field it expects and did not get), then the table is
        stepped with each. Returns what the table said. Nothing changes when anything is refused."""
        mine = {carried_name(self.machine, c): c for c in self.machine.carries if c.on_receive}
        prefix = f"{self.machine.name}."
        values: dict[str, Any] = {}
        for name, value in carried.items():
            if not str(name).startswith(prefix):
                continue  # another machine's field: its own carrier takes it
            carry = mine.get(str(name))
            if carry is None:
                raise CarriedRefusal(UNKNOWN_FIELD, f"{name}: this table has no input that takes it")
            bad = check_value(carry, value)
            if bad:
                raise CarriedRefusal(OUT_OF_RANGE, f"{name}: {bad}")
            values[str(name)] = value
        missing = sorted(set(mine) - set(values))
        if missing:
            raise CarriedRefusal(MISSING, f"{missing[0]}: the table expects it and the message does not carry it")
        state, said = self.state, []
        for name, carry in mine.items():
            value = values[name]
            given = carry.values.index(value) if carry.type == "symbol" else value
            params = self.machine.params_for(**{**self.params, carry.name: given})
            state, out, accepted = self.machine.run(state, carry.on_receive, params)
            if not accepted:
                raise CarriedRefusal(REJECTED, f"{name}: the table refuses it ({out})")
            said.append(out)
        self.state = state
        return said


def require_carry(caps: Mapping[str, bool] | None, carried: Mapping[str, Any], target: str = "") -> None:
    """Refuse a send whose carried state the link cannot hold: nothing leaves without it, and it is never dropped.

    A link claims ``carries`` when it keeps the carried bag whole and ``negotiate`` when it can settle the profile
    first. A link that declares nothing claims neither, and a link that claims ``carries`` without ``negotiate`` is
    refused too (carried state without an agreed profile is carried blind)."""
    if not carried:
        return
    flags = caps or {}
    missing = [f for f in ("carries", "negotiate") if not flags.get(f)]
    if missing:
        raise CarriedRefusal(
            UNSUPPORTED,
            f"the link to {target or 'the peer'} cannot carry {sorted(carried)}: it does not claim "
            f"{' and '.join(f'`{m}`' for m in missing)}, so the message is not sent without its carried state",
        )


def declaration_of(
    machines: Iterable[Machine], *, algorithms: Iterable[str] = (), signing_required: bool = False
) -> Declaration:
    """What an agent takes, from the ``carries`` of its tables (the Agent Card's ``accepts`` in a binding)."""
    fields = tuple(
        Field(carried_name(m, c), c.type, c.max, c.values, c.required, c.unverified)
        for m in machines
        for c in m.carries
        if c.on_receive
    )
    return Declaration(fields, tuple(algorithms), signing_required)


async def send_carried(
    carrier: Carrier, link: Any, target: str, task: str, *, sender: Sender, message_id: str = "", **kwargs: Any
) -> Any:
    """Send ``task`` to ``target`` with the state the carrier's table sends, over the negotiated profile.

    The table is stepped first (it may refuse), the link must claim ``carries`` and ``negotiate``, the profile is
    settled with the receiver (no silent downgrade), the packet is sealed, and the table keeps its new state only once
    the link took the message."""
    sent = carrier.outgoing()  # a table that refuses to send stops the message here (carried.rejected)
    caps = link.capabilities() if callable(getattr(link, "capabilities", None)) else None
    require_carry(caps, sent.carried, target)
    negotiate = getattr(link, "anegotiate", None)
    if negotiate is None:
        raise CarriedRefusal(UNSUPPORTED, f"the link to {target} has no way to negotiate")
    offer = sender.offer(sent.carried)
    profile = sender.settle(offer, await negotiate(target, sender.agent_id, offer))
    packet = sender.prepare(target, sent.carried, profile, message_id=message_id or uuid.uuid4().hex)
    context = kwargs.pop("context", None) or SendContext()
    result = await link.asend(target, task, context=replace(context, carried=packet.to_bag()), **kwargs)
    carrier.commit(sent)
    return result


def _machines(items: Mapping[str, Machine] | list[Machine]) -> list[Machine]:
    return list(items.values()) if isinstance(items, Mapping) else list(items)


def sent_names(sender: Mapping[str, Machine] | list[Machine]) -> list[str]:
    """The carried names the tables of a sender send (``<machine>.<field>``)."""
    return [f"{m.name}.{c.name}" for m in _machines(sender) for c in m.carries if c.on_send]


def link_problems(caps: Mapping[str, bool] | None, names: list[str], edge: str) -> list[str]:
    """CS-2: the link of an edge claims what carried state needs, ``carries`` and ``negotiate``, and holds together
    (a link that claims the one without the other is refused). A link that declares nothing claims nothing."""
    bad: list[str] = []
    if (caps or {}).get("carries") and not (caps or {}).get("negotiate"):
        bad.append(f"edge {edge}: the link claims `carries` without `negotiate`: carried state needs an agreed profile")
    for name in names:
        for flag in ("carries", "negotiate"):
            if not (caps or {}).get(flag):
                bad.append(f"edge {edge}: {name} cannot travel: the link does not claim `{flag}`")
    return bad


def owner_problems(
    sender: Mapping[str, Machine] | list[Machine], receiver: Mapping[str, Machine] | list[Machine], edge: str
) -> list[str]:
    """CS-6: every name a table of the sender sends is owned by a table of the receiver, with a type that holds it (a
    number no larger than the receiver's maximum, a symbol among its values)."""
    takes = {f"{m.name}.{c.name}": c for m in _machines(receiver) for c in m.carries if c.on_receive}
    bad: list[str] = []
    for m in _machines(sender):
        for c in m.carries:
            if not c.on_send:
                continue
            name = f"{m.name}.{c.name}"
            far = takes.get(name)
            if far is None:
                bad.append(f"edge {edge}: {name} is sent and no table of the receiver takes it")
            elif far.type != c.type:
                bad.append(f"edge {edge}: {name} is a {c.type} here and a {far.type} there")
            elif c.type == "nat" and far.max < c.max:
                bad.append(f"edge {edge}: {name} may be {c.max} here and the receiver takes at most {far.max}")
            elif c.type == "symbol" and not set(c.values) <= set(far.values):
                bad.append(
                    f"edge {edge}: {name} may say {sorted(set(c.values) - set(far.values))}, "
                    "which the receiver does not take"
                )
    return bad


def edge_problems(
    sender: Mapping[str, Machine] | list[Machine],
    receiver: Mapping[str, Machine] | list[Machine],
    caps: Mapping[str, bool] | None,
    edge: str,
) -> list[str]:
    """What is wrong with one edge ``a -> b`` of a team, for the state that travels on it (the verify-time refusal):
    the link (CS-2) and the owners and types on the far side (CS-6)."""
    return link_problems(caps, sent_names(sender), edge) + owner_problems(sender, receiver, edge)
