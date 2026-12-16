#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A real lab run feeds the model-call meter that the ``gauss`` admission measures."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from mas.lab.benchmark.execution import roles
from scaling_support import (
    isolate_lab_env,
    lab_ports,
    prepare_lab,
    stop_spawned_listeners,
    write_schedule_overlay,
)


@pytest.mark.asyncio
async def test_a_run_with_model_calls_moves_the_call_meter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.lab.benchmark.schedule.run_batch import run_mas_benchmark

    isolate_lab_env(monkeypatch, tmp_path)
    lab = prepare_lab(tmp_path)
    meters: list[roles.CallMeter] = []
    real_init = roles.CallMeter.__init__

    def spy(self: roles.CallMeter) -> None:
        real_init(self)
        meters.append(self)

    monkeypatch.setattr(roles.CallMeter, "__init__", spy)
    overlay = write_schedule_overlay(tmp_path, parallel=2, limit=2)
    cache = tmp_path / "trace-cache"
    cache.mkdir()
    try:
        ok = await run_mas_benchmark(
            lab / "experiment.yaml",
            progress=False,
            force=True,
            output_dir=tmp_path / f"out-{time.time_ns()}",
            trace_cache_dir=cache,
            experiment_overlays=[str(overlay)],
        )
    finally:
        stop_spawned_listeners(*lab_ports(lab))
    assert ok
    assert meters and meters[0].count() > 0
