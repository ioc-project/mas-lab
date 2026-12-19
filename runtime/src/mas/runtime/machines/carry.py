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

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from mas.runtime.boundary.agentcomm.protocol import AgentCommError, SendContext
from mas.runtime.machines.spec import Carry, Machine


class CarryRefused(ValueError):
    """The message must not leave (or must not be taken): the reason says which field and why."""


def carried_name(machine: Machine, carry: Carry) -> str:
    return f"{machine.name}.{carry.name}"


def check_value(carry: Carry, value: Any) -> str | None:
    """Why ``value`` may not travel as this field, or ``None`` when it may."""
    if carry.type == "nat":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return f"{value!r} is not a whole number >= 0"
        if value > carry.max:
            return f"{value} is over the maximum {carry.max}"
        return None
    if value not in carry.values:
        return f"{value!r} is not one of {list(carry.values)}"
    return None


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
                raise CarryRefused(f"{carried_name(self.machine, carry)}: the table refuses to send it ({out})")
            value = self.machine.env(nxt)[carry.source or carry.name]
            bad = check_value(carry, value)
            if bad:
                raise CarryRefused(f"{carried_name(self.machine, carry)}: {bad}")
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
                raise CarryRefused(f"{name}: this table has no input that takes it")
            bad = check_value(carry, value)
            if bad:
                raise CarryRefused(f"{name}: {bad}")
            values[str(name)] = value
        missing = sorted(set(mine) - set(values))
        if missing:
            raise CarryRefused(f"{missing[0]}: the table expects it and the message does not carry it")
        state, said = self.state, []
        for name, carry in mine.items():
            value = values[name]
            given = carry.values.index(value) if carry.type == "symbol" else value
            params = self.machine.params_for(**{**self.params, carry.name: given})
            state, out, accepted = self.machine.run(state, carry.on_receive, params)
            if not accepted:
                raise CarryRefused(f"{name}: the table refuses it ({out})")
            said.append(out)
        self.state = state
        return said


def require_carry(caps: Mapping[str, bool] | None, carried: Mapping[str, Any], target: str = "") -> None:
    """Refuse a send whose carried state the link cannot hold: nothing leaves without it, and it is never dropped.

    ``carries`` is claimed by a link that keeps the ``carried`` bag of the envelope whole and trusts it (the links of
    one process do; a wire link only when its hop is signed). A link that declares nothing does not claim it."""
    if carried and not (caps or {}).get("carries"):
        raise AgentCommError(
            f"the link to {target or 'the peer'} cannot carry {sorted(carried)}: it does not claim `carries`, "
            "so the message is not sent without its carried state"
        )


async def send_carried(carrier: Carrier, link: Any, target: str, task: str, **kwargs: Any) -> Any:
    """Send ``task`` to ``target`` with the state the carrier's table sends. The table is stepped first (it may refuse),
    the link must claim ``carries``, and the table keeps its new state only once the link took the message."""
    try:
        sent = carrier.outgoing()
    except CarryRefused as exc:
        raise AgentCommError(f"not sent: {exc}") from exc
    caps = link.capabilities() if callable(getattr(link, "capabilities", None)) else None
    require_carry(caps, sent.carried, target)
    context = kwargs.pop("context", None) or SendContext()
    result = await link.asend(target, task, context=replace(context, carried=sent.carried), **kwargs)
    carrier.commit(sent)
    return result


def edge_problems(
    sender: Mapping[str, Machine] | list[Machine],
    receiver: Mapping[str, Machine] | list[Machine],
    caps: Mapping[str, bool] | None,
    edge: str,
) -> list[str]:
    """What is wrong with one edge ``a -> b`` of a team, for the state that travels on it (the verify-time refusal).

    Every field a machine of ``a`` sends must be taken by a machine of ``b`` with the same name and a type that holds
    it (a number no larger than the receiver's maximum, a symbol among its values), and the link of the edge must claim
    ``carries``. A link that declares nothing does not: the edge is refused, never assumed."""

    def of(machines: Mapping[str, Machine] | list[Machine]) -> list[Machine]:
        return list(machines.values()) if isinstance(machines, Mapping) else list(machines)

    takes = {f"{m.name}.{c.name}": c for m in of(receiver) for c in m.carries if c.on_receive}
    bad: list[str] = []
    for m in of(sender):
        for c in m.carries:
            if not c.on_send:
                continue
            name = f"{m.name}.{c.name}"
            if not (caps or {}).get("carries"):
                bad.append(f"edge {edge}: {name} cannot travel: the link does not claim `carries`")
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
