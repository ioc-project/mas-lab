#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The timers of an agent's inbox: arm, replace, cancel and fire, for two timer ids.

An id is ``off`` or ``armed``. Arming an armed id replaces it, so its old due time never fires. Cancelling drops it.
When an armed timer is due it puts one message and is gone; a due notice for a timer that was replaced or cancelled
(a stale one) puts nothing. The delay and the clock are not in the table: it says what happens when a timer is due,
not when. Two ids stand for any number: they are independent, and each behaves as the other.
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

IDS = ("a", "b")


def _rules(i: str) -> tuple[Rule, ...]:
    return (
        Rule(f"arm_{i}", guard=f"{i} == 'off'", set={i: "'armed'"}, out="'armed'"),
        Rule(f"arm_{i}", guard=f"{i} == 'armed'", out="'replaced'"),
        Rule(f"cancel_{i}", guard=f"{i} == 'armed'", set={i: "'off'"}, out="'cancelled'"),
        Rule(f"cancel_{i}", guard=f"{i} == 'off'", out="'unknown'"),
        Rule(f"fire_{i}", guard=f"{i} == 'armed'", set={i: "'off'"}, out="'message'"),
        Rule(f"fire_{i}", guard=f"{i} == 'off'", out="'ignored'"),
        Rule(f"stale_{i}", out="'ignored'"),
    )


MACHINE = Machine(
    name="timer_inbox",
    doc=__doc__.strip().splitlines()[0],
    vars=tuple(Var(i, ("off", "armed"), "off") for i in IDS),
    observe=IDS,
    inputs=tuple(
        Input(f"{verb}_{i}", doc=doc, spec=(f"timer-events#{row}",))
        for i in IDS
        for verb, doc, row in (
            ("arm", "the agent arms the timer", "several-timers-per-agent-and-session"),
            ("cancel", "the agent cancels it", "several-timers-per-agent-and-session"),
            ("fire", "the timer that was armed last comes due", "a-timer-is-a-message"),
            ("stale", "a due notice for a timer that was replaced or cancelled arrives", "a-timer-is-a-message"),
        )
    ),
    rules=tuple(r for i in IDS for r in _rules(i)),
)
