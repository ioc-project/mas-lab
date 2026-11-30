#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Scenario ranking shared by the selectors that rank by score."""

from __future__ import annotations

from mas.lab.benchmark.execution.roles import PlannedRun, SelectContext


def ranked_scenarios(pool: list[PlannedRun], ctx: SelectContext) -> tuple[list[str], dict[str, float]]:
    """Scenario ids of *pool*, best score first, and their scores.

    ``ctx.scores`` must name every scenario in the pool: guessing a score for a missing one
    would silently rank it.
    """
    ids = {run.scenario_id for run in pool}
    missing = sorted(sid for sid in ids if sid not in ctx.scores)
    if missing:
        raise ValueError(f"no score for scenario(s) {missing}; scores cover {sorted(ctx.scores)}")
    ranking = {sid: float(ctx.scores[sid]) for sid in ids}
    return sorted(ids, key=lambda sid: (-ranking[sid], sid)), ranking


def of_scenarios(pool: list[PlannedRun], kept: set[str]) -> list[PlannedRun]:
    return [run for run in pool if run.scenario_id in kept]
