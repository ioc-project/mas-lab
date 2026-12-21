#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Why a run failed, and whether it runs again: transient failures retry, fatal ones stop.

A governance plugin that ends a run (a moderator whose budget blew up, a loop with no end) raises a
``ClassifiedFailure`` of class ``fatal``. Running it again repeats the same disaster, so the lab does not,
unless the lab says ``retry_fatal: true``.
"""

from __future__ import annotations

import json

import pytest
from mas.lab.benchmark.cache.trace_store import write_run_result
from mas.lab.benchmark.execution.retry import failure_class_of, run_with_retrier
from mas.lab.benchmark.execution.roles import PlannedRun, resolve_executor, resolve_role_plugin
from mas.lab.benchmark.execution.wire import RunResult, read_results, runs_to_retry
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass


def _retrier(**params):
    retrier = resolve_role_plugin("retrier", "native")
    retrier.validate_params({"max_attempts": 3, "backoff_s": 0, **params})
    return retrier


def _fatal(message: str = "budget exceeded") -> ClassifiedFailure:
    return ClassifiedFailure(message, failure_class=FailureClass.FATAL, code="BUDGET")


async def _run(do_run, **params):
    return await run_with_retrier(resolve_executor("native"), _retrier(**params), do_run)


def test_failure_class_is_read_from_an_exception_chain_and_from_a_result():
    wrapped = RuntimeError("turn failed")
    wrapped.__cause__ = _fatal()
    assert failure_class_of(wrapped) == "fatal"
    assert failure_class_of(RuntimeError("plain")) == ""
    assert failure_class_of({"status": "error", "failure_class": "transient"}) == "transient"
    assert failure_class_of({"metadata": {"failure_class": "fatal"}}) == "fatal"


@pytest.mark.asyncio
async def test_a_transient_failure_is_retried_until_it_works():
    calls = {"n": 0}

    def flaky(_deadline=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ClassifiedFailure("HTTP 503", failure_class=FailureClass.TRANSIENT)
        return {"status": "ok", "content": "done"}

    out = await _run(flaky)
    assert (out.status, out.attempts, calls["n"]) == ("ok", 3, 3)


@pytest.mark.asyncio
async def test_a_fatal_failure_is_not_retried_and_says_why():
    calls = {"n": 0}

    def exploded(_deadline=None):
        calls["n"] += 1
        raise _fatal("moderator budget exceeded")

    out = await _run(exploded)
    assert (out.status, out.attempts, calls["n"]) == ("error", 1, 1)
    assert out.failure_class == "fatal"
    assert out.error == "moderator budget exceeded"
    assert "fatal" in out.stopped


@pytest.mark.asyncio
async def test_a_fatal_class_on_a_returned_result_is_not_retried_either():
    calls = {"n": 0}

    def looping(_deadline=None):
        calls["n"] += 1
        return {"status": "error", "content": "the loop never ended", "failure_class": "fatal"}

    out = await _run(looping)
    assert (out.attempts, calls["n"], out.failure_class) == (1, 1, "fatal")


@pytest.mark.asyncio
async def test_a_lab_can_choose_to_retry_a_fatal_failure():
    calls = {"n": 0}

    def hallucinated_loop(_deadline=None):
        calls["n"] += 1
        if calls["n"] < 2:
            raise _fatal("endless run")
        return {"status": "ok", "content": "finished this time"}

    out = await _run(hallucinated_loop, retry_fatal=True)
    assert (out.status, out.attempts) == ("ok", 2)


def test_retry_fatal_must_be_a_boolean():
    with pytest.raises(ValueError, match="retry_fatal"):
        _retrier(retry_fatal="yes")


def test_result_json_records_the_failure_class_and_why_it_stopped(tmp_path):
    write_run_result(
        tmp_path, "error", 12.0, "budget exceeded", attempts=1, failure_class="fatal", stopped="not retried: fatal"
    )
    data = json.loads((tmp_path / "result.json").read_text())
    assert (data["failure_class"], data["not_retried"], data["error"]) == (
        "fatal",
        "not retried: fatal",
        "budget exceeded",
    )
    write_run_result(tmp_path, "ok", 1.0, "")
    assert "failure_class" not in json.loads((tmp_path / "result.json").read_text())


def test_a_later_round_does_not_retry_a_fatal_run_but_retries_a_transient_one(tmp_path):
    fatal_run, transient_run = PlannedRun("s", {"id": 1}, 0), PlannedRun("s", {"id": 2}, 0)
    for run, cls in ((fatal_run, "fatal"), (transient_run, "transient")):
        run_dir = tmp_path / "s" / f"item{run.item_id}" / "r1"
        run_dir.mkdir(parents=True)
        write_run_result(run_dir, "error", 1.0, f"{cls} failure", attempts=1, failure_class=cls)
    results = read_results(tmp_path, [fatal_run, transient_run])
    assert results[fatal_run.id] == RunResult(fatal_run.id, "error", "fatal failure", 1, "fatal")
    again, _spent, gave_up = runs_to_retry([fatal_run, transient_run], results, _retrier())
    assert again == [transient_run] and gave_up == [fatal_run.id]
    again, _spent, gave_up = runs_to_retry([fatal_run, transient_run], results, _retrier(retry_fatal=True))
    assert again == [fatal_run, transient_run] and gave_up == []
