#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The run selector kit is mutation-tested: each broken selector turns its named invariant red; registered ones pass."""

from __future__ import annotations

import random

import pytest
from kit_rows import one_row
from mas.lab.benchmark.execution.roles import NoParams, PlannedRun
from mas.testkit.contracts.run_selector import (
    INVARIANTS,
    RunSelectorConformance,
    RunSelectorSubject,
    run_invariants,
)


class Good(NoParams):
    """Keeps the scenarios scoring above the lowest, best first; the whole pool when nothing is scored."""

    plugin_id = "good"
    DEFAULT = False
    pool = "all"
    PARAM_NAMES = frozenset()
    RANKS_BY_SCORE = True

    def select(self, pool, ctx):
        if not pool:
            return []
        ids = {r.scenario_id for r in pool}
        missing = sorted(i for i in ids if i not in ctx.scores)
        if missing:
            raise ValueError(f"no score for {missing}")
        order = sorted(ids, key=lambda i: (-ctx.scores[i], i))
        kept = set(order[: max(1, (len(order) + 1) // 2)])
        return [r for r in pool if r.scenario_id in kept]


class Invents(Good):
    def select(self, pool, ctx):
        return [*super().select(pool, ctx), PlannedRun("ghost", {"id": "g"}, 0)] if pool else []


class Repeats(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        return out + out[:1]


class Chance(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        return random.sample(out, len(out))[: max(1, len(out) - random.randint(0, 1))]


class Remembers(Good):
    calls = 0

    def select(self, pool, ctx):
        type(self).calls += 1
        out = super().select(pool, ctx)
        return out[:1] if type(self).calls > 5 else out


class MutatesPool(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        pool.sort(key=lambda r: r.run_idx)
        return out


class MutatesScores(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        ctx.scores["seen"] = 1.0 if hasattr(ctx.scores, "__setitem__") else 0
        return out


class FailsOnEmpty(Good):
    def select(self, pool, ctx):
        if not pool:
            raise IndexError("no first run")
        return super().select(pool, ctx)


class KeepsNothing(Good):
    def select(self, pool, ctx):
        return [r for r in super().select(pool, ctx) if r.scenario_id != "only"]


class Guesses(Good):
    def select(self, pool, ctx):
        scores = {i: ctx.scores.get(i, 0.0) for i in {r.scenario_id for r in pool}}
        order = sorted(scores, key=lambda i: (-scores[i], i))
        kept = set(order[: max(1, (len(order) + 1) // 2)])
        return [r for r in pool if r.scenario_id in kept]


class FirstHalf(Good):
    """Keeps the first half of the pool as it arrives, whatever the scores."""

    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        return out[: max(1, len(out) // 2)] if len(out) > 1 else out


class KeepsWorst(Good):
    def select(self, pool, ctx):
        if not pool:
            return []
        ids = {r.scenario_id for r in pool}
        missing = [i for i in ids if i not in ctx.scores]
        if missing:
            raise ValueError(f"no score for {missing}")
        order = sorted(ids, key=lambda i: (ctx.scores[i], i))
        kept = set(order[: max(1, (len(order) + 1) // 2)])
        return [r for r in pool if r.scenario_id in kept]


class BadPool(Good):
    pool = "everything"


class AcceptsAnything(Good):
    def validate_params(self, params):
        return None


class Overkeeps(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        return out + [r for r in pool if r.scenario_id not in {o.scenario_id for o in out}][:1]


class KeepsPartOfScenario(Good):
    def select(self, pool, ctx):
        out = super().select(pool, ctx)
        return out[:-1] if len(pool) > 1 else out


def verdict(cls: type, inv_id: str) -> str:
    subject = RunSelectorSubject(cls, cls.__name__, budgets=[({}, lambda n: (n + 1) // 2)])
    return one_row(run_invariants(subject, [inv_id]))[2]


class KeepsAll(Good):
    """Keeps the whole pool: it ranks nothing and declares no budget."""

    RANKS_BY_SCORE = False

    def select(self, pool, ctx):
        return list(pool)


class RanksByScoreAndKeepsAll(KeepsAll):
    """Declares that it ranks by score and keeps the whole pool, a missing score included."""

    RANKS_BY_SCORE = True


def test_a_selector_that_ranks_nothing_is_outside_the_score_invariants() -> None:
    assert [verdict(KeepsAll, i) for i in ("RS-06", "RS-08")] == ["outside", "outside"]
    assert verdict(KeepsAll, "RS-07") == "ok"


def test_a_selector_with_no_budget_is_outside_the_budget_invariant() -> None:
    rows = run_invariants(RunSelectorSubject(KeepsAll, "keeps-all"), ["RS-10"])
    assert one_row(rows)[2] == "outside"


MUTANTS = [
    (RanksByScoreAndKeepsAll, "RS-06"),
    (Invents, "RS-01"),
    (Repeats, "RS-01"),
    (Chance, "RS-02"),
    (Remembers, "RS-02"),
    (MutatesPool, "RS-03"),
    (FailsOnEmpty, "RS-04"),
    (KeepsNothing, "RS-05"),
    (Guesses, "RS-06"),
    (FirstHalf, "RS-07"),
    (KeepsWorst, "RS-08"),
    (BadPool, "RS-09"),
    (AcceptsAnything, "RS-09"),
    (Overkeeps, "RS-10"),
    (KeepsPartOfScenario, "RS-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(RunSelectorConformance):
    plugin_class = Good
