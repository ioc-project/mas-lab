#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from mas.lab.benchmark.pipeline.adapter import LegacyStepAdapter
from mas.lab.benchmark.pipeline.keys import RunKey
from mas.lab.benchmark.pipeline.models import StepOutput


def test_legacy_adapter_wraps_stepoutput() -> None:
    class _Step:
        type = "extract_trace_stats"
        config = {}
        name = "stats"

        async def execute(self, ctx):
            return StepOutput(data={"n_llm_calls": 2}, files=[])

    adapter = LegacyStepAdapter(_Step())
    import asyncio

    out = asyncio.run(adapter.execute(None, key=RunKey("e", "s", "i", "r1")))
    assert out.data["n_llm_calls"] == 2
    assert out.metadata.get("hit") is False
