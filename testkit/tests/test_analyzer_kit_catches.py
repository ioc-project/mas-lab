#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The analyzer kit is mutation-tested: each broken analyzer turns its named invariant red; registered ones pass."""

from __future__ import annotations

import json
import random

import pytest
from mas.lab.benchmark.execution.roles import NoParams
from mas.lab.benchmark.execution.wire import read_results, run_run_dir
from mas.testkit.contracts.analyzer import INVARIANTS, AnalyzerConformance, AnalyzerSubject, run_invariants


class Good(NoParams):
    plugin_id = "good"
    REPORT_FACTS = {"planned": "planned", "complete": "complete", "incomplete": "incomplete"}

    def report(self, ctx):
        results = read_results(ctx.results_root, ctx.runs, ctx.dir_names)
        return {
            "planned": len(ctx.runs),
            "complete": sum(1 for r in results.values() if r.complete),
            "incomplete": sorted(i for i, r in results.items() if not r.complete),
        }

    def analyze(self, ctx):
        report = self.report(ctx)
        out = ctx.results_root / "analysis"
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text(json.dumps(report), encoding="utf-8")
        return report


class CountsAnyResult(Good):
    """Counts a run that left a result of any status as complete."""

    def report(self, ctx):
        out = super().report(ctx)
        results = read_results(ctx.results_root, ctx.runs, ctx.dir_names)
        out["complete"] = sum(1 for r in results.values() if r.status != "missing")
        return out


class ForgetsMissing(Good):
    def report(self, ctx):
        out = super().report(ctx)
        results = read_results(ctx.results_root, ctx.runs, ctx.dir_names)
        out["incomplete"] = sorted(i for i, r in results.items() if r.status not in ("ok", "cached", "missing"))
        return out


class MiscountsScenario(Good):
    REPORT_FACTS = {**Good.REPORT_FACTS, "by_scenario": ("scenarios", "planned", "complete")}

    def report(self, ctx):
        out = super().report(ctx)
        results = read_results(ctx.results_root, ctx.runs, ctx.dir_names)
        table = {}
        for r in ctx.runs:
            row = table.setdefault(r.scenario_id, {"planned": 0, "complete": 0})
            row["planned"] += 1
            row["complete"] += 1 if results[r.id].complete else 0
        first = next(iter(table))
        table[first]["planned"] -= 1
        return {**out, "scenarios": table}


class NotJson(Good):
    def analyze(self, ctx):
        return {**super().analyze(ctx), "root": ctx.results_root}


class TupleKeys(Good):
    def analyze(self, ctx):
        return {**super().analyze(ctx), "pair": (1, 2)}


class ReadsRaw(Good):
    def report(self, ctx):
        done = [
            json.loads(run_run_dir(ctx.results_root, r, ctx.dir_names).joinpath("result.json").read_text())
            for r in ctx.runs
        ]
        return {"planned": len(ctx.runs), "complete": sum(1 for d in done if d["status"] == "ok")}


class Chance(Good):
    def analyze(self, ctx):
        return {**super().analyze(ctx), "id": random.random()}


class UsesCwd(Good):
    def analyze(self, ctx):
        import os

        return {**super().analyze(ctx), "cwd": os.getcwd()}


class WritesIntoRuns(Good):
    def analyze(self, ctx):
        for r in ctx.runs:
            folder = run_run_dir(ctx.results_root, r, ctx.dir_names)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "analysis.json").write_text("{}")
        return super().analyze(ctx)


class RewritesResult(Good):
    def analyze(self, ctx):
        for r in ctx.runs:
            f = run_run_dir(ctx.results_root, r, ctx.dir_names) / "result.json"
            if f.exists():
                f.write_text(f.read_text() + " ")
        return super().analyze(ctx)


class MutatesRuns(Good):
    def analyze(self, ctx):
        out = super().analyze(ctx)
        ctx.runs.reverse()
        return out


class MutatesItems(Good):
    def analyze(self, ctx):
        for r in ctx.runs:
            r.item["seen"] = True
        return super().analyze(ctx)


class Constant(Good):
    def analyze(self, ctx):
        return {"planned": len(ctx.runs)}


class Remembers(Good):
    def __init__(self):
        self.total = 0

    def analyze(self, ctx):
        out = super().analyze(ctx)
        self.total += out["complete"]
        return {**out, "complete": self.total}


class WritesBeside(Good):
    def analyze(self, ctx):
        (ctx.results_root.parent / "report.json").write_text("{}")
        return super().analyze(ctx)


class Lax(Good):
    def validate_params(self, params):
        return None


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(AnalyzerSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (NotJson, "AN-01"),
    (TupleKeys, "AN-01"),
    (ReadsRaw, "AN-02"),
    (Chance, "AN-03"),
    (UsesCwd, "AN-03"),
    (WritesIntoRuns, "AN-04"),
    (RewritesResult, "AN-04"),
    (MutatesRuns, "AN-05"),
    (MutatesItems, "AN-05"),
    (Constant, "AN-06"),
    (Remembers, "AN-07"),
    (WritesBeside, "AN-08"),
    (Lax, "AN-09"),
    (CountsAnyResult, "AN-10"),
    (ForgetsMissing, "AN-10"),
    (MiscountsScenario, "AN-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class NoFacts(Good):
    """Declares nothing about what its report counts."""

    REPORT_FACTS = None


def test_an_analyzer_that_declares_no_report_facts_is_not_held_to_them() -> None:
    # kills: AN-10 run on, or listed as skipped for, an analyzer that declares nothing about what it counts
    assert run_invariants(AnalyzerSubject(NoFacts, "NoFacts"), ["AN-10"]) == []
    rows = run_invariants(AnalyzerSubject(NoFacts, "NoFacts"))
    assert {r[0] for r in rows} == set(INVARIANTS) - {"AN-10"}
    assert {r[2] for r in rows} == {"ok"}


def test_an_analyzer_that_declares_empty_report_facts_is_red() -> None:
    # kills: a declaration with nothing in it passing for a check
    class Empty(Good):
        REPORT_FACTS = {}

    assert verdict(Empty, "AN-10") in ("fail", "error")


class TestGoodConformance(AnalyzerConformance):
    plugin_class = Good
