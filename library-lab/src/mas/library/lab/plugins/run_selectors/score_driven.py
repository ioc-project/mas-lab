#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep the scenarios scoring at or above the median."""

from __future__ import annotations

from mas.lab.benchmark.execution.roles import NoParams, PlannedRun, SelectContext
from mas.library.lab.plugins.run_selectors._util import of_scenarios, ranked_scenarios


class ScoreDrivenSelector(NoParams):
    plugin_id = "score_driven"
    pool = "all"
    RANKS_BY_SCORE = True  # it ranks scenarios by their scores and refuses one with no score
    PARAM_NAMES = frozenset()
    BUDGETS = (({}, lambda n: n - n // 2),)
    """The scenarios scoring at or above the median, out of n with distinct scores: read by the conformance kit."""

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        if not pool:
            return []
        _, ranking = ranked_scenarios(pool, ctx)
        values = sorted(ranking.values())
        median = values[len(values) // 2]
        return of_scenarios(pool, {sid for sid, score in ranking.items() if score >= median})
