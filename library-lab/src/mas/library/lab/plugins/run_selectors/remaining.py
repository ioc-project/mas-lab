#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep the whole pool: for a batch, the runs without a complete result."""

from __future__ import annotations

from mas.lab.benchmark.execution.roles import NoParams, PlannedRun, SelectContext


class RemainingSelector(NoParams):
    plugin_id = "remaining"
    DEFAULT = True
    pool = "incomplete"
    RANKS_BY_SCORE = False  # it ranks nothing: it keeps the whole pool
    PARAM_NAMES = frozenset()
    BUDGETS = (({}, lambda n: n),)
    """It keeps every scenario of the pool: read by the conformance kit."""

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        return list(pool)
