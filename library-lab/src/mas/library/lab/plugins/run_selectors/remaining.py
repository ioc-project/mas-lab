#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep the whole pool: for a batch, the runs without a complete result."""

from __future__ import annotations

from mas.lab.benchmark.execution.roles import NoParams, PlannedRun, SelectContext


class RemainingSelector(NoParams):
    plugin_id = "remaining"
    DEFAULT = True
    pool = "incomplete"
    PARAM_NAMES = frozenset()

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        return list(pool)
