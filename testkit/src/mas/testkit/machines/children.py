#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The children an agent spawns: how many are alive, and how many the session has spawned.

``live`` is the children alive, ``spawned`` the children the session has started in all (the budget, which stopping a
child does not give back). A spawn is refused once the budget is spent, and always from a parent at the depth ceiling;
a refusal leaves both counts alone. A turn can be run on a live child, and a child is stopped when it is alive; stopping
one that is not alive says so and changes nothing. The budget is bounded here (three) so the state space is finite; the
real ledger's is not. The kit also checks the real ledger against ``build(n)`` for larger budgets.
"""

from __future__ import annotations

from mas.testkit.machines.model import Input, Machine, Rule, Var

BOUND = 3


def build(bound: int = BOUND) -> Machine:
    """The table with the spawn budget at ``bound``."""
    counts = tuple(range(bound + 1))
    return Machine(
        name="children",
        doc=__doc__.strip().splitlines()[0],
        vars=(Var("live", counts, 0), Var("spawned", counts, 0)),
        observe=("live", "spawned"),
        inputs=(
            Input("spawn", doc="a child is spawned", spec=("plugin-apis#spawn-within-budget",)),
            Input(
                "spawn_deep",
                doc="a child is spawned from a parent at the depth ceiling",
                spec=("plugin-apis#spawn-too-deep",),
            ),
            Input(
                "run",
                where="live > 0",
                doc="a turn is run on a live child",
                spec=("plugin-apis#run-a-live-child",),
            ),
            Input("stop", doc="a child is stopped", spec=("plugin-apis#stop-a-live-child",)),
        ),
        rules=(
            Rule(
                "spawn",
                guard=f"spawned < {bound}",
                set={"live": "live + 1", "spawned": "spawned + 1"},
                out="'spawned'",
                spec=("plugin-apis#spawn-within-budget",),
            ),
            Rule(
                "spawn",
                guard=f"spawned == {bound}",
                out="'refuse'",
                accepted=False,
                spec=("plugin-apis#spawn-over-budget",),
            ),
            Rule("spawn_deep", out="'refuse'", accepted=False),
            Rule("run", out="'answer'"),
            Rule("stop", guard="live > 0", set={"live": "live - 1"}, out="'stopped'"),
            Rule("stop", guard="live == 0", out="'unknown'", spec=("plugin-apis#stop-an-unknown-child",)),
        ),
    )


MACHINE = build()
