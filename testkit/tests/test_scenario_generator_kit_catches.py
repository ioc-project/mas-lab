#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The scenario generator kit is mutation-tested: each broken generator turns its invariant red."""

from __future__ import annotations

import random

import pytest
from mas.lab.benchmark.execution.roles import PlannedRun, reject_unknown_keys
from mas.runtime.registry import get_registry
from mas.testkit.contracts.scenario_generator import (
    INVARIANTS,
    REGISTERED,
    ScenarioGeneratorConformance,
    ScenarioGeneratorSubject,
    run_invariants,
)


class Good:
    plugin_id = "good"
    default_scheduler = "coverage"

    def validate_params(self, params):
        reject_unknown_keys(params or {}, set(), plugin_id=self.plugin_id)

    def generate(self, ctx):
        return [
            PlannedRun(s, item, r) for s in ctx.scenario_ids for item in ctx.dataset_items for r in range(ctx.n_runs)
        ]


class Drops(Good):
    def generate(self, ctx):
        return super().generate(ctx)[:-1]


class Invents(Good):
    def generate(self, ctx):
        return [*super().generate(ctx), PlannedRun("ghost", ctx.dataset_items[0], 0)]


class CopiesItems(Good):
    def generate(self, ctx):
        return [PlannedRun(r.scenario_id, dict(r.item), r.run_idx) for r in super().generate(ctx)]


class StringIndex(Good):
    def generate(self, ctx):
        return [PlannedRun(r.scenario_id, r.item, str(r.run_idx)) for r in super().generate(ctx)]


class OutOfRange(Good):
    def generate(self, ctx):
        return [PlannedRun(r.scenario_id, r.item, r.run_idx + 1) for r in super().generate(ctx)]


class Repeats(Good):
    def generate(self, ctx):
        out = super().generate(ctx)
        return out + out[:1]


class Chance(Good):
    def generate(self, ctx):
        out = super().generate(ctx)
        random.shuffle(out)
        return out


class Mutates(Good):
    def generate(self, ctx):
        ctx.dataset_items[0]["touched"] = True
        return super().generate(ctx)


class MutatesScenarios(Good):
    def generate(self, ctx):
        out = super().generate(ctx)
        ctx.scenario_ids.reverse()
        return out


class SkipsReplicate(Good):
    def generate(self, ctx):
        return [r for r in super().generate(ctx) if not (r.run_idx == 1 and r.scenario_id == "s1")]


class ReplicatesOnlyFirst(Good):
    def generate(self, ctx):
        out = super().generate(ctx)
        return out if ctx.n_runs else out[:2]


class DependsOnReplicates(Good):
    def generate(self, ctx):
        return [r for r in super().generate(ctx) if ctx.n_runs < 3 or r.scenario_id != "s3"]


class DropsAScenario(Good):
    def generate(self, ctx):
        return [r for r in super().generate(ctx) if r.scenario_id != "s3"]


class Bloats(Good):
    def generate(self, ctx):
        return [PlannedRun(s, i, r) for s in ctx.scenario_ids for i in ctx.dataset_items for r in range(2 * ctx.n_runs)]


class KeyErrors(Good):
    def generate(self, ctx):
        return super().generate(ctx)


class Lax(Good):
    def validate_params(self, params):
        return None


class BadScheduler(Good):
    default_scheduler = "no_such_scheduler"


class Picky(Good):
    """Takes ``only`` (a list of scenario ids) and answers a KeyError for one that does not exist."""

    def validate_params(self, params):
        reject_unknown_keys(params or {}, {"only"}, plugin_id=self.plugin_id)

    def generate(self, ctx):
        only = ctx.params.get("only")
        if only is None:
            return super().generate(ctx)
        return [
            PlannedRun(s, i, r)
            for s in [{x: x for x in ctx.scenario_ids}[o] for o in only]
            for i in ctx.dataset_items
            for r in range(ctx.n_runs)
        ]


def verdict(cls: type, inv_id: str, **kw) -> str:
    (row,) = run_invariants(ScenarioGeneratorSubject(cls, cls.__name__, **kw), [inv_id])
    return row[2]


PICKY = {"design": lambda sids, items: {"only": sids[:2]}, "bad_designs": [{"only": ["nope"]}]}

MUTANTS = [
    (Drops, "SG-05", {}),
    (Invents, "SG-01", {}),
    (CopiesItems, "SG-01", {}),
    (StringIndex, "SG-01", {}),
    (OutOfRange, "SG-01", {}),
    (Repeats, "SG-02", {}),
    (Chance, "SG-03", {}),
    (Mutates, "SG-04", {}),
    (MutatesScenarios, "SG-04", {}),
    (SkipsReplicate, "SG-05", {}),
    (DependsOnReplicates, "SG-06", {}),
    (Lax, "SG-07", {}),
    (Picky, "SG-07", PICKY),
    (BadScheduler, "SG-08", {}),
    (
        DropsAScenario,
        "SG-09",
        {"expected": lambda ctx: {(s, i["id"]) for s in ctx.scenario_ids for i in ctx.dataset_items}},
    ),
    (Bloats, "SG-10", {}),
]


ALL_PAIRS = {"expected": lambda ctx: {(s, i["id"]) for s in ctx.scenario_ids for i in ctx.dataset_items}}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i, **ALL_PAIRS) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_generator_declaring_no_meaning_fails_sg09() -> None:
    # kills: a generator with no declared meaning of its design being excused
    assert verdict(Good, "SG-09") in ("fail", "error")


def test_a_generator_with_no_default_scheduler_holds_sg08() -> None:
    # the host uses coverage then: a contract of every generator, not a feature to declare
    class NoDefault(Good):
        default_scheduler = ""

    assert verdict(NoDefault, "SG-08", **ALL_PAIRS) == "ok"


@pytest.mark.parametrize(("cls", "inv_id", "kw"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i, _ in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str, kw: dict) -> None:
    assert verdict(cls, inv_id, **kw) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i, _ in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ScenarioGeneratorConformance):
    plugin_class = Good
    expected = staticmethod(lambda ctx: {(s, i["id"]) for s in ctx.scenario_ids for i in ctx.dataset_items})


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "scenario_generator")


def test_every_registered_generator_has_a_design() -> None:
    assert set(_registered()) == set(REGISTERED)
