#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model calls of pipeline steps are counted apart from the agents' and printed when a batch ends."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from mas.lab.benchmark.pipeline import usage
from mas.lab.benchmark.pipeline.adapter import LegacyStepAdapter
from mas.lab.benchmark.pipeline.models import StepOutput


def test_calls_add_up_by_step_and_model_and_a_new_batch_starts_empty() -> None:
    usage.reset()
    usage.record("judge", {"model_calls": {"gpt-4o": 3}})
    usage.record("judge", {"model_calls": {"gpt-4o": 2, "mini": 1}})
    usage.record("propose", {"model_calls": {"gpt-4o": 4}})
    usage.record("plot", {"hit": False})  # a step that called no model leaves no row
    usage.record("empty", {"model_calls": {}})
    assert usage.snapshot() == {"judge": {"gpt-4o": 5, "mini": 1}, "propose": {"gpt-4o": 4}}
    assert usage.summary_lines() == [
        "judge: gpt-4o 5, mini 1",
        "propose: gpt-4o 4",
        "total 10 (apart from the agents' own calls)",
    ]
    usage.reset()
    assert usage.summary_lines() == []


def test_the_scheduler_path_records_the_calls_a_step_reports() -> None:
    class _Step:
        name = "eval_mce"
        type = "eval_mce"
        resource = "judge"
        config: dict = {}

        async def execute(self, ctx):
            return StepOutput(data={}, files=[], metadata={"model_calls": {"gpt-4o": 7}})

    usage.reset()
    adapter = LegacyStepAdapter(_Step())
    asyncio.run(adapter.execute(SimpleNamespace(), key=SimpleNamespace(), input_digests=[]))
    assert usage.snapshot() == {"eval_mce": {"gpt-4o": 7}}
    usage.reset()


def test_the_batch_summary_prints_the_calls_and_nothing_when_there_were_none(capsys) -> None:
    from mas.lab.benchmark.schedule.run_batch.finalize import _print_model_calls

    usage.reset()
    _print_model_calls()
    assert capsys.readouterr().out == ""
    usage.record("eval_mce", {"model_calls": {"gpt-4o": 12}})
    _print_model_calls()
    out = capsys.readouterr().out
    assert "Pipeline model calls (own infra and limits):" in out
    assert "  eval_mce: gpt-4o 12" in out
    usage.reset()
