#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The runner is told when the attempt's executor.timeout ends, so it can cancel its own session work."""

from __future__ import annotations

import time

import pytest

from . import test_golden_pipeline_path as _golden

smoke_env = _golden.smoke_env  # re-exported pytest fixture


@pytest.mark.timeout(120)
def test_the_runner_gets_the_attempt_deadline(smoke_env, monkeypatch) -> None:
    from mas.lab.benchmark.schedule.run_batch import execute
    from mas.lab.benchmark.worker import run_benchmark_sync
    from mas.lab.runners.protocol import RunResult

    seen: list[float | None] = []

    def fake(ctx):
        deadline = ctx.extra["run_deadline"]
        seen.append(None if deadline is None else deadline - time.monotonic())
        return RunResult(content="ok", status="ok")

    monkeypatch.setattr(execute, "invoke_runner", fake)
    output_dir, trace_cache_dir = smoke_env
    run_benchmark_sync(
        _golden.SMOKE_EXP,
        force=True,
        single_run=True,
        max_runs=1,
        output_dir=output_dir,
        trace_cache_dir=trace_cache_dir,
    )
    assert seen, "the run did not reach the runner"
    assert seen[0] is None, "no executor.timeout means no deadline"
