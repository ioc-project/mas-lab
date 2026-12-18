#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Who is active: one slot of an agent (agent, session, context id), run from its spec.

``idle``: the inbox queues messages, but the logic and the model loop do not run. ``active``: a turn runs.
``waiting``: a turn runs and waits for the answers of delegations it sent. A turn that passes its token (a send with
the end flag) is idle: that is the state of its ``TurnLog`` (``turn_end.py``).

The machine is the spec ``activation`` of the runtime (``mas/runtime/machines/specs/activation.yaml``), run by the
engine of ``mas.runtime.machines.spec``: ``(slot, event, limit) -> (slot, output)``, pure and total. The slot holds two
counters, the turns running and the answers awaited; the state is read from them. An event the state does not allow
leaves the slot as it is and outputs ``REFUSE``. The outputs say what the host must do: ``BEGIN`` (run the turn),
``COUNT`` (nothing else changes), ``WAIT`` (a delegation is open), ``RESUME`` (its last answer came), ``DRAIN`` (the
slot is idle: serve its queue). ``docs/design/activation-state.md`` has the table, written from the spec.
"""

from __future__ import annotations

from dataclasses import dataclass

from mas.runtime.machines import spec as _spec

IDLE, ACTIVE, WAITING = "idle", "active", "waiting"
BEGIN, COUNT, WAIT, RESUME, DRAIN, REFUSE = "begin", "count", "wait", "resume", "drain", "refuse"

SPEC = _spec.load("activation")
_RUN = SPEC.run
_NO_LIMIT = SPEC.params_for()


def _states_allowing(event: str) -> frozenset[str]:
    """The states an event is accepted in, read off the spec (a refusal is a row too, but not an allowance)."""
    graph = SPEC.bounded().reachable()
    return frozenset(SPEC.env(graph.states[a])["state"] for a, inp, _b, _o, ok in graph.edges if inp == event and ok)


# event -> the states it is allowed in
EVENTS: dict[str, frozenset[str]] = {i.name: _states_allowing(i.name) for i in SPEC.inputs}


class Refused(Exception):
    """The event is not allowed in the state of the slot."""


@dataclass(frozen=True)
class Slot:
    """The turns running in a slot and the answers it waits for."""

    turns: int = 0
    open: int = 0

    @property
    def state(self) -> str:
        return WAITING if self.open else ACTIVE if self.turns else IDLE


def step(slot: Slot, event: str, limit: int | None = None) -> tuple[Slot, str]:
    """The transition: the next slot and the output. ``limit`` bounds the answers a ``delegate`` may leave open."""
    state, output, _ = _RUN((slot.turns, slot.open), event, _NO_LIMIT if limit is None else (limit,))
    return Slot(*state), output


class Activation:
    """A slot that applies the spec to its own counters (a state tuple, owned by whoever holds the slot)."""

    __slots__ = ("_state",)

    def __init__(self) -> None:
        self._state = SPEC.initial()

    @property
    def slot(self) -> Slot:
        return Slot(*self._state)

    @slot.setter
    def slot(self, value: Slot) -> None:
        self._state = (value.turns, value.open)

    @property
    def state(self) -> str:
        turns, open_ = self._state
        return WAITING if open_ else ACTIVE if turns else IDLE

    @property
    def turns(self) -> int:
        return self._state[0]

    @property
    def open(self) -> int:
        return self._state[1]

    def encode(self) -> dict[str, int]:
        """The slot as a checkpoint holds it, from the variables of the spec."""
        return SPEC.encode(self._state)

    def restore(self, data: dict[str, int]) -> None:
        self._state = SPEC.decode(data)

    def on(self, event: str, limit: int | None = None) -> str:
        """Apply ``event``; return the output, or raise :class:`Refused`."""
        after, output, accepted = _RUN(self._state, event, _NO_LIMIT if limit is None else (limit,))
        if not accepted:
            if event == "delegate" and limit is not None and self._state[1] >= limit:
                raise Refused(f"this turn already waits for {self._state[1]} delegations (the limit is {limit})")
            raise Refused(f"{event} is not allowed while {self.state}")
        self._state = after
        return output
