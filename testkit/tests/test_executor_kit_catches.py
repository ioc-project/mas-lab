#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The executor kit is mutation-tested: each broken executor turns its named invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
import time

import pytest
from mas.lab.benchmark.execution.retry import hidden_peer_failure
from mas.lab.benchmark.execution.roles import AttemptResult, NoParams
from mas.runtime.registry import get_registry
from mas.testkit.contracts.executor import INVARIANTS, ExecutorConformance, ExecutorSubject, run_invariants

RUNNER_GRACE_S = 5.0


class Good(NoParams):
    plugin_id = "good"
    timeout_s = 300.0

    def is_complete(self, result_dict, *, status, error=""):
        return status != "error"

    async def attempt(self, do_run, *, before_attempt=None):
        if before_attempt is not None:
            try:
                await before_attempt()
            except Exception as exc:
                return AttemptResult({}, "error", str(exc) or type(exc).__name__, "", fatal=True)
        limit = float(self.timeout_s)
        deadline = time.monotonic() + limit
        try:
            result = await asyncio.wait_for(asyncio.to_thread(do_run, deadline), timeout=limit + RUNNER_GRACE_S)
        except TimeoutError:
            return AttemptResult({}, "error", f"run timed out after {limit:g}s")
        except Exception as exc:
            return AttemptResult({}, "error", str(exc) or type(exc).__name__)
        return self.outcome(result)

    def outcome(self, result):
        if not isinstance(result, dict):
            return AttemptResult({}, "error", f"the runner returned {type(result).__name__}, not a result")
        output = str(result.get("content") or "")
        if result.get("status") == "error":
            return AttemptResult(result, "error", output or "execution error", output)
        if hidden_peer_failure(output):
            return AttemptResult(result, "error", output, output)
        return AttemptResult(result, "ok", "", output)


class Retries(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        return await super().attempt(do_run, before_attempt=before_attempt) if got.status == "error" else got


class PastDeadline(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        try:
            return AttemptResult(await asyncio.to_thread(do_run, time.monotonic() - 1.0), "ok")
        except Exception as exc:
            return AttemptResult({}, "error", str(exc) or "failed")


class Raises(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        result = await asyncio.to_thread(do_run, time.monotonic() + 5)
        return AttemptResult(
            result,
            "error" if result.get("status") == "error" else "ok",
            "x" if result.get("status") == "error" else "",
            "",
        )


class NoReason(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        return AttemptResult(got.result, got.status, "" if got.status == "error" else got.error, got.output, got.fatal)


class ErrorsAsOk(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        return AttemptResult(got.result, "ok" if got.error == "execution error" else got.status, got.error, got.output)


class ChangesResult(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        got.result.pop("nested", None)
        return got


class RunsAnyway(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        if before_attempt is not None:
            try:
                await before_attempt()
            except Exception:
                pass
        return await super().attempt(do_run)


class NotFatal(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        return AttemptResult(got.result, got.status, got.error, got.output, fatal=False)


class NoTimeout(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        try:
            result = await asyncio.to_thread(do_run, time.monotonic() + float(self.timeout_s))
        except Exception as exc:
            return AttemptResult({}, "error", str(exc) or "failed")
        return AttemptResult(result, "ok", "", str(result.get("content") or ""))


class SwallowsCancel(Good):
    async def attempt(self, do_run, *, before_attempt=None):
        try:
            return await super().attempt(do_run, before_attempt=before_attempt)
        except asyncio.CancelledError:
            return AttemptResult({}, "error", "cancelled")


class Leaks(Good):
    last = None

    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        if got.status == "error":
            type(self).last = got
        elif type(self).last is not None:
            return AttemptResult(got.result, "error", "an earlier attempt failed", got.output)
        return got


class Mixes(Good):
    def __init__(self):
        self.current = None

    async def attempt(self, do_run, *, before_attempt=None):
        got = await super().attempt(do_run, before_attempt=before_attempt)
        self.current = got
        await asyncio.sleep(0.05)
        return self.current


class AllComplete(Good):
    def is_complete(self, result_dict, *, status, error=""):
        return True


class ImpureComplete(Good):
    def is_complete(self, result_dict, *, status, error=""):
        result_dict["checked"] = True
        return status != "error"


class MissesHidden(Good):
    def outcome(self, result):
        output = str(result.get("content") or "")
        return AttemptResult(
            result,
            "error" if result.get("status") == "error" else "ok",
            "x" * (result.get("status") == "error"),
            output,
        )  # noqa: E501


class FlagsAnyFailureWord(Good):
    def outcome(self, result):
        got = super().outcome(result)
        if "fail" in got.output and got.status == "ok":
            return AttemptResult(result, "error", got.output, got.output)
        return got


class TrustsRunner(Good):
    def outcome(self, result):
        return AttemptResult(result, "ok", "", "") if result.get("status") != "error" else super().outcome(result)


class AcceptsAnything(Good):
    def validate_params(self, params):
        return None


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(ExecutorSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Retries, "EX-01"),
    (PastDeadline, "EX-01"),
    (Raises, "EX-02"),
    (NoReason, "EX-03"),
    (ErrorsAsOk, "EX-03"),
    (ChangesResult, "EX-04"),
    (RunsAnyway, "EX-05"),
    (NotFatal, "EX-05"),
    (NoTimeout, "EX-06"),
    (SwallowsCancel, "EX-07"),
    (Leaks, "EX-08"),
    (Mixes, "EX-08"),
    (AllComplete, "EX-09"),
    (ImpureComplete, "EX-09"),
    (AcceptsAnything, "EX-10"),
    (MissesHidden, "EX-11"),
    (FlagsAnyFailureWord, "EX-11"),
    (TrustsRunner, "EX-12"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ExecutorConformance):
    plugin_class = Good


FINDINGS = {
    "native": {
        "EX-02": "a runner result whose content is None comes back with output None, not text",
        "EX-12": "a runner that returns None (or anything but a mapping) makes attempt raise an AttributeError instead of giving an error result",  # noqa: E501
        "EX-03": "a runner that raises an exception with no message (RuntimeError(), a bare assert) gives an error with no reason",  # noqa: E501
    }
}


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "executor")


@pytest.mark.parametrize("name", _registered())
def test_registered_executor_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("executor", name).load_class()
    known = FINDINGS.get(name, {})
    rows = run_invariants(ExecutorSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip") and i not in known] == []


@pytest.mark.parametrize(
    ("name", "inv_id"),
    [
        pytest.param(n, i, marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {why}"))
        for n, found in FINDINGS.items()
        for i, why in found.items()
    ],
)
def test_registered_executor_finding(name: str, inv_id: str) -> None:
    cls = get_registry().resolve_by_type("executor", name).load_class()
    (row,) = run_invariants(ExecutorSubject(cls, name), [inv_id])
    assert row[2] == "ok", row[3]
