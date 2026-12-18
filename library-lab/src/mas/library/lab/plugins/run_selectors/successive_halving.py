#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep the best-scoring scenarios: a fraction of them, or an exact number."""

from __future__ import annotations

from typing import Any

from mas.lab.benchmark.execution.roles import PlannedRun, SelectContext, reject_unknown_keys
from mas.library.lab.plugins.run_selectors._util import of_scenarios, ranked_scenarios

DEFAULT_KEEP_FRACTION = 0.5


class SuccessiveHalvingSelector:
    plugin_id = "successive_halving"
    pool = "all"
    RANKS_BY_SCORE = True  # it ranks scenarios by their scores and refuses one with no score
    PARAM_NAMES = frozenset({"keep_fraction", "keep_n"})
    BUDGETS = (
        ({"keep_n": 1}, lambda n: 1),
        ({"keep_n": 2}, lambda n: min(2, n)),
        ({"keep_n": 50}, lambda n: n),
        ({}, lambda n: max(1, int(n * 0.5 + 0.5))),
        ({"keep_fraction": 1.0}, lambda n: n),
        ({"keep_fraction": 0.34}, lambda n: max(1, int(n * 0.34 + 0.5))),
    )
    """What the params keep, out of n scenarios with distinct scores: read by the conformance kit."""

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        reject_unknown_keys(params, set(self.PARAM_NAMES), plugin_id=self.plugin_id)
        keep_n = params.get("keep_n")
        if keep_n is not None and (isinstance(keep_n, bool) or int(keep_n) < 1):
            raise ValueError("keep_n must be >= 1")
        fraction = float(params.get("keep_fraction", DEFAULT_KEEP_FRACTION))
        if not 0.0 < fraction <= 1.0:
            raise ValueError("keep_fraction must be in (0, 1]")

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        self.validate_params(ctx.params)
        if not pool:
            return []
        ordered, _ = ranked_scenarios(pool, ctx)
        keep_n = ctx.params.get("keep_n")
        if keep_n is not None:
            n_keep = min(int(keep_n), len(ordered))
        else:
            n_keep = max(1, int(round(len(ordered) * float(ctx.params.get("keep_fraction", DEFAULT_KEEP_FRACTION)))))
        return of_scenarios(pool, set(ordered[:n_keep]))
