#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The inbox host of an agent: a timer, the messages waiting and the slot, as one machine.

It is the product of the timer inbox, the activation slot and the queue between them, with the synchronisations the
design states: a due timer *is* a message the agent sends itself; a message to an idle slot is the ``start`` event
(the slot becomes active and the turn runs); a message to an active slot waits in the queue; when the turn ends the
slot takes everything that waits as one batch and starts the next turn, or goes idle when nothing waits.

The three tables it composes are checked on their own (``timer_inbox``, ``activation``, ``dp_scheduler``); this one
checks that the real host runs them together as the table of the product says, which none of them can: that a fired
timer starts a turn at an idle slot and queues behind a running one, that a stale or cancelled timer puts nothing,
that no message is lost or taken twice, and that the slot is never idle while a message waits.

One timer id and a queue of at most two stand for any number; each message that waits counts once.
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

BOUND = 2
_ROOM = "not (slot == 'active' and queued == {bound})"
_TIMER = ("timer-events#a-timer-is-a-message",)
_SLOT = ("timer-events#on-the-activation-machine",)
_SEVERAL = ("timer-events#several-timers-per-agent-and-session",)


def build(bound: int = BOUND) -> Machine:
    """The table with a queue of at most ``bound`` messages."""
    room = _ROOM.format(bound=bound)
    return Machine(
        name="host_flow",
        doc=__doc__.strip().splitlines()[0],
        vars=(
            Var("timer", ("off", "armed"), "off"),
            Var("queued", tuple(range(bound + 1)), 0),
            Var("slot", ("idle", "active"), "idle"),
        ),
        observe=("timer", "queued", "slot"),
        inputs=(
            Input("arm", doc="the agent arms its timer (an armed one is replaced)", spec=_SEVERAL),
            Input("cancel", doc="the agent cancels the timer", spec=_SEVERAL),
            Input(
                "fire",
                where=room,
                doc="the timer armed last comes due: it puts a message from the agent to itself",
                spec=_TIMER,
            ),
            Input("stale", doc="a due notice for a timer that was replaced or cancelled arrives", spec=_TIMER),
            Input("msg", where=room, doc="a message arrives that is queued (an inform)", spec=_SLOT),
            Input("end", where="slot == 'active'", doc="the turn that runs ends", spec=_SLOT),
        ),
        rules=(
            Rule("arm", guard="timer == 'off'", set={"timer": "'armed'"}, out="'armed'"),
            Rule("arm", guard="timer == 'armed'", out="'replaced'"),
            Rule("cancel", guard="timer == 'armed'", set={"timer": "'off'"}, out="'cancelled'"),
            Rule("cancel", guard="timer == 'off'", out="'unknown'"),
            # a due timer is a message: the idle slot begins a turn on it, a running one queues it
            Rule(
                "fire",
                guard="timer == 'armed' and slot == 'idle'",
                set={"timer": "'off'", "slot": "'active'"},
                out="'begin'",
            ),
            Rule(
                "fire",
                guard="timer == 'armed' and slot == 'active'",
                set={"timer": "'off'", "queued": "queued + 1"},
                out="'queued'",
            ),
            Rule("fire", guard="timer == 'off'", out="'ignored'"),
            Rule("stale", out="'ignored'"),
            Rule("msg", guard="slot == 'idle'", set={"slot": "'active'"}, out="'begin'"),
            Rule("msg", guard="slot == 'active'", set={"queued": "queued + 1"}, out="'queued'"),
            # the turn ends: everything that waits is one batch for the next turn; with nothing waiting the slot is idle
            Rule("end", guard="queued > 0", set={"queued": "0"}, out="'batch'"),
            Rule("end", guard="queued == 0", set={"slot": "'idle'"}, out="'drain'"),
        ),
    )


MACHINE = build()
