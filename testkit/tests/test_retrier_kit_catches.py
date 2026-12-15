#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The retrier kit is mutation-tested: each broken retrier turns its named invariant red; registered ones pass."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

import pytest
from mas.lab.benchmark.execution.retry import lab_run_error_is_retryable
from mas.lab.benchmark.execution.roles import AttemptRecord, RetryDecision, reject_unknown_keys
from mas.runtime.registry import get_registry
from mas.testkit.contracts.retrier import INVARIANTS, RetrierConformance, RetrierSubject, run_invariants


class Good:
    """Retries a non-fatal error up to ``max_attempts`` tries with a doubling wait, capped at a minute."""

    plugin_id = "good"

    def __init__(self) -> None:
        self.max_attempts = 3
        self.backoff_s = 1.0

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        reject_unknown_keys(params, {"max_attempts", "backoff_s"}, plugin_id=self.plugin_id)
        attempts = params.get("max_attempts", 3)
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")
        backoff = params.get("backoff_s", 1.0)
        if isinstance(backoff, bool) or not isinstance(backoff, (int, float)) or not 0 <= backoff < 3600:
            raise ValueError("backoff_s must be a finite number >= 0")
        self.max_attempts, self.backoff_s = attempts, float(backoff)

    def decide(self, history: Sequence[AttemptRecord]) -> RetryDecision:
        if not history or history[-1].status != "error" or history[-1].fatal or len(history) >= self.max_attempts:
            return RetryDecision(False, 0.0, "stop")
        if not lab_run_error_is_retryable(history[-1].error, status="error"):
            return RetryDecision(False, 0.0, "final")
        return RetryDecision(True, min(60.0, self.backoff_s * 2 ** (len(history) - 1)), "again")


class RetriesAuth(Good):
    def decide(self, history):
        if history and history[-1].status == "error" and not history[-1].fatal and len(history) < self.max_attempts:
            return RetryDecision(True, 0.1, "again")
        return super().decide(history)


class GivesUpOnTimeouts(Good):
    def decide(self, history):
        if history and "timed out" in history[-1].error:
            return RetryDecision(False, 0.0, "stop")
        return super().decide(history)


class BadShape(Good):
    def decide(self, history):
        d = super().decide(history)
        return RetryDecision("yes" if d.retry else "", d.delay_s, d.reason)


class Raises(Good):
    def decide(self, history):
        return super().decide(history) if history[0].error != "" else (_ for _ in ()).throw(IndexError("x"))


class NegativeDelay(Good):
    def decide(self, history):
        d = super().decide(history)
        return RetryDecision(d.retry, -1.0 if d.retry else 0.0, d.reason)


class TrustsHints(Good):
    def decide(self, history):
        d = super().decide(history)
        if d.retry and "retry-after" in history[-1].error.lower():
            return RetryDecision(True, 1e12, d.reason)
        return d


class WaitsWhenStopping(Good):
    def decide(self, history):
        d = super().decide(history)
        return RetryDecision(d.retry, 0.0 if d.retry else 5.0, d.reason)


class Chance(Good):
    def decide(self, history):
        d = super().decide(history)
        return RetryDecision(d.retry and random.random() < 0.9, d.delay_s, d.reason)


class Counts(Good):
    def __init__(self):
        super().__init__()
        self.seen = 0

    def decide(self, history):
        self.seen += 1
        d = super().decide(history)
        return RetryDecision(d.retry and self.seen < 40, d.delay_s, d.reason)


class EditsHistory(Good):
    def decide(self, history):
        d = super().decide(history)
        if isinstance(history, list) and history:
            history.append(history[-1])
        return d


class RetriesSuccess(Good):
    def decide(self, history):
        if history and history[-1].status == "cached":
            return RetryDecision(True, 1.0, "again")
        return super().decide(history)


class RetriesFatal(Good):
    def decide(self, history):
        if history and history[-1].fatal and history[-1].error == "":
            return RetryDecision(True, 1.0, "again")
        return super().decide(history)


class NeverStops(Good):
    def decide(self, history):
        d = super().decide(history)
        return RetryDecision(
            history[-1].status == "error" and not history[-1].fatal if history else False, d.delay_s, d.reason
        )


class Resumes(Good):
    def decide(self, history):
        if len(history) > 40 and history[-1].status == "error" and not history[-1].fatal:
            return RetryDecision(True, 1.0, "again")
        return super().decide(history)


class OffByOne(Good):
    def decide(self, history):
        if history and history[-1].status == "error" and not history[-1].fatal:
            return RetryDecision(len(history) <= self.max_attempts, 1.0, "again")
        return super().decide(history)


class LaxUnknown(Good):
    def validate_params(self, params):
        return super().validate_params({k: v for k, v in (params or {}).items() if k in {"max_attempts", "backoff_s"}})


class HalfApplied(Good):
    def validate_params(self, params):
        if "max_attempts" in (params or {}):
            self.max_attempts = params["max_attempts"]
        super().validate_params(params)


class LaxNumbers(Good):
    def validate_params(self, params):
        params = params or {}
        reject_unknown_keys(params, {"max_attempts", "backoff_s"}, plugin_id=self.plugin_id)
        self.max_attempts = params.get("max_attempts", 3)
        self.backoff_s = float(params.get("backoff_s", 1.0))


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(RetrierSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (BadShape, "RT-01"),
    (Raises, "RT-01"),
    (NegativeDelay, "RT-02"),
    (TrustsHints, "RT-02"),
    (WaitsWhenStopping, "RT-02"),
    (Chance, "RT-03"),
    (EditsHistory, "RT-03"),
    (Counts, "RT-04"),
    (RetriesSuccess, "RT-05"),
    (RetriesFatal, "RT-06"),
    (NeverStops, "RT-07"),
    (Resumes, "RT-07"),
    (OffByOne, "RT-08"),
    (HalfApplied, "RT-09"),
    (LaxUnknown, "RT-09"),
    (LaxNumbers, "RT-10"),
    (RetriesAuth, "RT-11"),
    (GivesUpOnTimeouts, "RT-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(RetrierConformance):
    plugin_class = Good


FINDINGS = {
    "native": {
        "RT-02": "a retry-after hint in the error text, however large, becomes the wait: one hostile or broken endpoint sleeps the run for years",  # noqa: E501
        "RT-10": "backoff_s accepts nan and infinity, so a decision can carry a nan or infinite wait",
    }
}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "retrier")


@pytest.mark.parametrize("name", _registered())
def test_registered_retrier_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("retrier", name).load_class()
    known = FINDINGS.get(name, {})
    rows = run_invariants(RetrierSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip") and i not in known] == []


@pytest.mark.parametrize(
    ("name", "inv_id"),
    [
        pytest.param(n, i, marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {why}"))
        for n, found in FINDINGS.items()
        for i, why in found.items()
    ],
)
def test_registered_retrier_finding(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("retrier", name).load_class()
    (row,) = run_invariants(RetrierSubject(cls, name), [inv_id])
    assert row[2] == "ok", row[3]
