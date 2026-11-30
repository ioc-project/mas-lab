#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Test run selector: keep the runs of the single best-scoring scenario."""

from __future__ import annotations

from typing import Any

from mas.lab.benchmark.execution.roles import PlannedRun, SelectContext, reject_unknown_keys


class TopScenarioSelector:
    plugin_id = "top_scenario"
    pool = "all"
    PARAM_NAMES = frozenset()

    def validate_params(self, params: dict[str, Any]) -> None:
        reject_unknown_keys(params or {}, set(), plugin_id=self.plugin_id)

    def select(self, pool: list[PlannedRun], ctx: SelectContext) -> list[PlannedRun]:
        best = max((run.scenario_id for run in pool), key=lambda sid: ctx.scores[sid], default=None)
        return [run for run in pool if run.scenario_id == best]
