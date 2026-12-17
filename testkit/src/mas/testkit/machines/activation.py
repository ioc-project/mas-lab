#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The activation slot: who is active in one slot of an agent (agent, session, context id).

The slot holds the turns running and the delegation answers awaited. It is ``idle`` with neither, ``active`` with a
turn running, ``waiting`` while an answer is awaited. The counters are bounded here (two of each) so the machine has a
finite state space; the real counters are not. The delegation limit of the real call is the same bound. The kit also
checks the real slot against ``build(n)`` for larger bounds (``MC-08``).
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

BOUND = 2


def build(bound: int = BOUND) -> Machine:
    """The table with both counters bounded at ``bound``. The kit checks the real slot against a larger one too."""
    return Machine(
        name="activation",
        doc=__doc__.strip().splitlines()[0],
        vars=(Var("turns", tuple(range(bound + 1)), 0), Var("open", tuple(range(bound + 1)), 0)),
        derived=(("state", "'waiting' if open > 0 else 'active' if turns > 0 else 'idle'"),),
        observe=("turns", "open", "state"),
        inputs=(
            Input(
                "start",
                where=f"turns < {bound}",
                doc="a turn begins (idle to active; another turn is counted)",
                spec=("activation-state#start",),
            ),
            Input("finish", doc="a turn is over", spec=("activation-state#finish",)),
            Input(
                "delegate",
                doc="a call is sent and its answer is wanted, up to the limit",
                spec=("activation-state#delegate",),
            ),
            Input("answer", doc="a delegation's answer came back", spec=("activation-state#answer",)),
        ),
        rules=(
            Rule("start", set={"turns": "turns + 1"}, out="'begin' if turns == 0 and open == 0 else 'count'"),
            Rule(
                "finish",
                guard="turns > 0",
                set={"turns": "turns - 1"},
                out="'drain' if turns == 1 and open == 0 else 'count'",
            ),
            Rule("finish", guard="turns == 0", out="'refuse'", accepted=False),
            Rule("delegate", guard=f"open < {bound}", set={"open": "open + 1"}, out="'wait'"),
            Rule("delegate", guard=f"open == {bound}", out="'refuse'", accepted=False),
            Rule("answer", guard="open > 0", set={"open": "open - 1"}, out="'resume' if open == 1 else 'wait'"),
            Rule("answer", guard="open == 0", out="'refuse'", accepted=False),
        ),
    )


MACHINE = build()
