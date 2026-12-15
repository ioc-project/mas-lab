#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The eval metric kit is mutation-tested: each broken metric turns its named invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
import itertools
import socket
from typing import Any

import pytest
from mas.library.eval.metrics import EvalMetric, MetricContext, RunInputs
from mas.runtime.registry import get_registry
from mas.testkit.certify import known_findings
from mas.testkit.contracts.eval_metric import (
    INVARIANTS,
    EvalMetricConformance,
    EvalMetricSubject,
    run_invariants,
    subject_for,
)


class Good(EvalMetric):
    """Counts the events of the native trace: the same run gives the same number, a missing trace is an error."""

    metric_id = "good_count"
    description = "The number of events in the native trace."
    requires_llm = False

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        path = inputs.require("native_trace")
        n = len([line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()])
        return {"value": float(n), "reasoning": f"{n} events", "error": None}


class BadId(Good):
    metric_id = "Bad-Id"


class BadUnit(Good):
    unit = "galaxy"  # type: ignore[assignment]


class BadEvidence(Good):
    evidence = "vibes"  # type: ignore[assignment]


class NoInputs(Good):
    input_kinds = frozenset()


class UnknownInput(Good):
    input_kinds = frozenset({"native_trace", "crystal_ball"})


class NoDescription(Good):
    description = ""


class SyncCompute(Good):
    def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:  # type: ignore[override]
        return {"value": 1.0, "reasoning": "", "error": None}


class NotAMapping(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> Any:
        return [1.0]


class BooleanValue(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": True, "reasoning": "", "error": None}


class NanValue(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": float("nan"), "reasoning": "", "error": None}


class NoReasoning(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": 1.0, "error": None}


class ValueWithError(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": 1.0, "reasoning": "", "error": "judge refused"}


class SilentNothing(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": None, "reasoning": "", "error": None}


class Drifts(Good):
    """A score that moves every time it is asked."""

    def __init__(self) -> None:
        self._n = itertools.count()

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {"value": float(next(self._n)), "reasoning": "", "error": None}


class Remembers(Good):
    """A run scored right after a different one gets a point more: the score depends on the run before it."""

    last: Any = None

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        score = await super().compute(inputs, ctx)
        previous, type(self).last = type(self).last, inputs.run_dir
        if previous not in (None, inputs.run_dir):
            score["value"] += 1.0
        return score


class WritesIntoTheRun(Good):
    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        assert inputs.run_dir is not None
        (inputs.run_dir / "score.json").write_text("{}", encoding="utf-8")
        return await super().compute(inputs, ctx)


class ZeroWhenMissing(Good):
    """A run it cannot read is scored 0, which reads as a result."""

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        try:
            return await super().compute(inputs, ctx)
        except FileNotFoundError:
            return {"value": 0.0, "reasoning": "no trace", "error": None}


class ZeroWhenGone(Good):
    """It scores 0 when the file is not there, though it was handed the path."""

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        path = inputs.native_trace
        if path is None or not path.exists():
            return {"value": 0.0, "reasoning": "", "error": None}
        return await super().compute(inputs, ctx)


class CallsHome(Good):
    """Declares it needs no judge, then asks a server."""

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        try:
            socket.create_connection(("203.0.113.9", 80), timeout=1)
        except OSError:
            pass
        return await super().compute(inputs, ctx)


class Interleaves(Good):
    """Keeps the run it scores on the instance, across a suspension: runs scored together read each other's."""

    async def compute(self, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        self.current = inputs
        await asyncio.sleep(0)
        return await Good.compute(self, self.current, ctx)


class ExtraIdInBatch(Good):
    @classmethod
    async def compute_batch(cls, metrics: Any, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        out = await super().compute_batch(metrics, inputs, ctx)
        out["phantom"] = {"value": 1.0, "reasoning": "", "error": None}
        return out


class BatchDisagrees(Good):
    @classmethod
    async def compute_batch(cls, metrics: Any, inputs: RunInputs, ctx: MetricContext) -> dict[str, Any]:
        return {m.metric_id: {"value": 42.0, "reasoning": "", "error": None} for m in metrics}


class TestGood(EvalMetricConformance):
    plugin_class = Good


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(subject_for(cls, cls.__name__, {}), [inv_id])
    return row[2]


@pytest.mark.parametrize(
    ("cls", "inv_id"),
    [
        (BadId, "EM-01"),
        (BadUnit, "EM-01"),
        (BadEvidence, "EM-01"),
        (NoInputs, "EM-01"),
        (UnknownInput, "EM-01"),
        (NoDescription, "EM-01"),
        (SyncCompute, "EM-01"),
        (NotAMapping, "EM-02"),
        (BooleanValue, "EM-02"),
        (NanValue, "EM-02"),
        (NoReasoning, "EM-02"),
        (ValueWithError, "EM-03"),
        (SilentNothing, "EM-03"),
        (Drifts, "EM-04"),
        (Remembers, "EM-05"),
        (WritesIntoTheRun, "EM-06"),
        (ZeroWhenMissing, "EM-07"),
        (ZeroWhenGone, "EM-07"),
        (CallsHome, "EM-08"),
        (Interleaves, "EM-09"),
        (ExtraIdInBatch, "EM-10"),
        (BatchDisagrees, "EM-10"),
    ],
)
def test_a_broken_metric_turns_its_invariant_red(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) == "fail"


def test_every_invariant_has_a_mutant_that_turns_it_red() -> None:
    covered = {
        "EM-01", "EM-02", "EM-03", "EM-04", "EM-05", "EM-06", "EM-07", "EM-08", "EM-09", "EM-10",
    }  # fmt: skip
    assert covered == set(INVARIANTS)


def test_a_good_metric_holds_every_invariant() -> None:
    rows = run_invariants(subject_for(Good, "good", {}))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []


def test_a_metric_that_needs_a_judge_model_is_declared_and_not_scored() -> None:
    class Judge(Good):
        requires_llm = True

    rows = {i: v for i, _, v, _ in run_invariants(subject_for(Judge, "judge", {}))}
    assert rows["EM-01"] == "ok"
    assert {v for i, v in rows.items() if i != "EM-01"} == {"skip"}


def test_a_metric_that_reads_files_of_its_own_shape_says_so() -> None:
    class Own(Good):
        KIT_FILES = {"native_trace": ("traces/events.jsonl", "{}\n{}\n{}\n")}

    subject = subject_for(Own, "own", {})
    assert isinstance(subject, EvalMetricSubject)
    assert subject.inputs(Own.input_kinds).native_trace.read_text() == "{}\n{}\n{}\n"
    assert verdict(Own, "EM-04") == "ok"


# ---- the registered metrics ----------------------------------------------------------------------------------------


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "eval_metric")


@pytest.mark.parametrize("name", _registered())
def test_registered_metric_holds(name: str) -> None:
    cls = get_registry().resolve(f"mas.eval_metric.{name}").load_class()
    known = {i for (k, p, i) in known_findings() if k == "eval_metric" and p == name}
    rows = run_invariants(subject_for(cls, name, {}))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip") and i not in known] == []
