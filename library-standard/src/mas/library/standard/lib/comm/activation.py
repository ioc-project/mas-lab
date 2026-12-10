#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Who is active: the Mealy machine of one slot of an agent (agent, session, context id).

``idle``: the inbox queues messages, but the logic and the model loop do not run. ``active``: a turn runs.
``waiting``: a turn runs and waits for the answers of delegations it sent. A turn that passes its token (a send with
the end flag) is idle: that is the state of its ``TurnLog`` (``turn_end.py``).

The machine is the pure, total function :func:`step`: ``(slot, event, limit) -> (slot, output)``. The slot holds two
counters, the turns running and the answers awaited; the state is read from them. An event the state does not allow
leaves the slot as it is and outputs ``REFUSE``. The outputs say what the host must do: ``BEGIN`` (run the turn),
``COUNT`` (nothing else changes), ``WAIT`` (a delegation is open), ``RESUME`` (its last answer came), ``DRAIN`` (the
slot is idle: serve its queue). ``docs/design/activation-state.md`` has the table; the TLA+ model checks it.
"""

from __future__ import annotations

from dataclasses import dataclass

IDLE, ACTIVE, WAITING = "idle", "active", "waiting"
BEGIN, COUNT, WAIT, RESUME, DRAIN, REFUSE = "begin", "count", "wait", "resume", "drain", "refuse"

# event -> the states it is allowed in
EVENTS: dict[str, frozenset[str]] = {
    "start": frozenset({IDLE, ACTIVE, WAITING}),  # a turn begins (idle -> active; another turn is counted)
    "finish": frozenset({ACTIVE, WAITING}),  # a turn is over
    "delegate": frozenset({IDLE, ACTIVE, WAITING}),  # a call is sent and its answer is wanted
    "answer": frozenset({WAITING}),  # that answer came back
}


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
    state = slot.state
    if state not in EVENTS[event] or (event == "finish" and not slot.turns):  # a turn finishes only if one runs
        return slot, REFUSE
    if event == "delegate" and limit is not None and slot.open >= limit:
        return slot, REFUSE
    if event == "start":
        return Slot(slot.turns + 1, slot.open), BEGIN if state == IDLE else COUNT
    if event == "finish":
        after = Slot(slot.turns - 1, slot.open)
        return after, DRAIN if after.state == IDLE else COUNT
    if event == "delegate":
        return Slot(slot.turns, slot.open + 1), WAIT
    after = Slot(slot.turns, slot.open - 1)
    return after, RESUME if not after.open else WAIT


class Activation:
    """A slot that applies :func:`step` to itself."""

    def __init__(self) -> None:
        self.slot = Slot()

    @property
    def state(self) -> str:
        return self.slot.state

    @property
    def turns(self) -> int:
        return self.slot.turns

    @property
    def open(self) -> int:
        return self.slot.open

    def on(self, event: str, limit: int | None = None) -> str:
        """Apply ``event``; return the output, or raise :class:`Refused`."""
        after, output = step(self.slot, event, limit)
        if output == REFUSE:
            if event == "delegate" and limit is not None and self.open >= limit:
                raise Refused(f"this turn already waits for {self.open} delegations (the limit is {limit})")
            raise Refused(f"{event} is not allowed while {self.state}")
        self.slot = after
        return output
