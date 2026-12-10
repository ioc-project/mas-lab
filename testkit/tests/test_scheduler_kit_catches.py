#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The scheduler kit is mutation-tested: each broken scheduler turns its named invariant red; registered ones pass."""

from __future__ import annotations

import random
import time

import pytest
from mas.lab.benchmark.execution.roles import NoParams, PlannedRun
from mas.runtime.registry import get_registry
from mas.testkit.contracts.scheduler import INVARIANTS, SchedulerConformance, SchedulerSubject, run_invariants


class Good(NoParams):
    plugin_id = "good"

    def order(self, runs, ctx):
        return sorted(runs, key=lambda r: (r.scenario_id, str(r.item.get("id")), r.run_idx))


class Drops(Good):
    def order(self, runs, ctx):
        return super().order(runs, ctx)[:-1]


class Repeats(Good):
    def order(self, runs, ctx):
        out = super().order(runs, ctx)
        return out + out[:1]


class Invents(Good):
    def order(self, runs, ctx):
        out = super().order(runs, ctx)
        return out[:-1] + [PlannedRun("ghost", {"id": "x"}, 0)] if out else out


class CopiesItems(Good):
    def order(self, runs, ctx):
        return [PlannedRun(r.scenario_id, dict(r.item), r.run_idx) for r in super().order(runs, ctx)]


class Chance(Good):
    def order(self, runs, ctx):
        out = super().order(runs, ctx)
        random.shuffle(out)
        return out


class Alternates(Good):
    calls = 0

    def order(self, runs, ctx):
        type(self).calls += 1
        out = super().order(runs, ctx)
        return out[::-1] if type(self).calls % 2 else out


class SortsInPlace(Good):
    def order(self, runs, ctx):
        runs.sort(key=lambda r: (r.scenario_id, r.run_idx))
        return runs


class MutatesItems(Good):
    def order(self, runs, ctx):
        for r in runs:
            r.item["seen"] = True
        return super().order(runs, ctx)


class NeedsContext(Good):
    def order(self, runs, ctx):
        rank = {s: i for i, s in enumerate(ctx.scenario_ids)}
        return sorted(runs, key=lambda r: (rank[r.scenario_id], r.run_idx))


class Remembers(Good):
    def __init__(self):
        self.seen = []

    def order(self, runs, ctx):
        self.seen.extend(runs)
        out = super().order(runs, ctx)
        if len(self.seen) > 60:
            return out[::-1]
        return out


class ReversesReplicates(Good):
    def order(self, runs, ctx):
        return sorted(runs, key=lambda r: (r.scenario_id, str(r.item.get("id")), -r.run_idx))


class ShapedByHint(Good):
    """Takes the hint and reorders by it, without declaring it."""

    def order(self, runs, ctx):
        out = super().order(runs, ctx)
        return out[::-1] if ctx.parallel_scenarios == 1 else out


class Slow(Good):
    def order(self, runs, ctx):
        if len(runs) > 5000:
            time.sleep(5)
        return super().order(runs, ctx)


class DeclaredHint(ShapedByHint):
    uses_parallel_scenarios = True


class AcceptsAnything:
    plugin_id = "lax"

    def validate_params(self, params):
        return None

    def order(self, runs, ctx):
        return list(runs)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SchedulerSubject(cls, cls.__name__, time_limit=0.5), [inv_id])
    return row[2]


MUTANTS = [
    (Drops, "SC-01"),
    (Repeats, "SC-01"),
    (Invents, "SC-01"),
    (CopiesItems, "SC-01"),
    (Chance, "SC-02"),
    (Alternates, "SC-02"),
    (SortsInPlace, "SC-03"),
    (MutatesItems, "SC-03"),
    (NeedsContext, "SC-04"),
    (Remembers, "SC-05"),
    (AcceptsAnything, "SC-06"),
    (ReversesReplicates, "SC-07"),
    (ShapedByHint, "SC-08"),
    (Slow, "SC-09"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_scheduler_that_declares_the_hint_is_not_held_to_it() -> None:
    assert verdict(DeclaredHint, "SC-08") == "skip"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SchedulerConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "scheduler")


@pytest.mark.parametrize("name", _registered())
def test_registered_scheduler_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("scheduler", name).load_class()
    rows = run_invariants(SchedulerSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
