#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine kit is mutation-tested: each broken engine turns its named invariant red; real ones pass."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.contracts.engine import CallDescription
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.contracts.engine import INVARIANTS, EngineConformance, EngineSubject, run_invariants


class _Provider:
    kind = "openai"

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        return {"role": "assistant", "content": "ok", "finish_reason": "stop"}


class TestSimulatedEngine(EngineConformance):
    make = staticmethod(lambda: SimulatedEngine())


class TestLiveEngine(EngineConformance):
    make = staticmethod(lambda: LiveLlmEngine(llm_provider=_Provider(), use_cache=False, model="stub"))


def _red(make: Any) -> set[str]:
    report = run_invariants(EngineSubject(make, "mutant"))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class Undeclared(SimulatedEngine):
    capabilities = frozenset({"llm", "summarize"})  # claims a completion it does not have


class Hidden(SimulatedEngine):
    capabilities = frozenset()  # has describe() and does not say so


class Raises(SimulatedEngine):
    async def ainvoke(self, io):
        if io.op == "TOOL_CALL":
            raise RuntimeError("boom")
        return await super().ainvoke(io)


class WrongId(SimulatedEngine):
    async def ainvoke(self, io):
        got = await super().ainvoke(io)
        return got.model_copy(update={"correlation_id": got.correlation_id + 1})


class SilentError(SimulatedEngine):
    async def ainvoke(self, io):
        if io.op == "MEMORY_OP":
            return EngineIoReturn(correlation_id=io.correlation_id, response_kind="ERROR", next_step="STOP", text="")
        return await super().ainvoke(io)


class Drifts(SimulatedEngine):
    reads = 0

    def describe(self):
        type(self).reads += 1
        return CallDescription(model=f"m{type(self).reads}")


class RemembersTurn(SimulatedEngine):
    seen = 0

    async def ainvoke(self, io):
        type(self).seen += 1
        got = await super().ainvoke(io)
        return got.model_copy(update={"text": f"{got.text}#{type(self).seen}"})


class SwallowsCancel(SimulatedEngine):
    async def ainvoke(self, io):
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            return EngineIoReturn(correlation_id=io.correlation_id, response_kind="ERROR", next_step="STOP", text="x")
        return await super().ainvoke(io)


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (Undeclared, "EN-02"),
        (Hidden, "EN-02"),
        (Raises, "EN-03"),
        (WrongId, "EN-03"),
        (SilentError, "EN-04"),
        (Drifts, "EN-05"),
        (RemembersTurn, "EN-06"),
        (SwallowsCancel, "EN-07"),
    ],
)
def test_a_broken_engine_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_is_listed() -> None:
    assert set(INVARIANTS) == {f"EN-0{i}" for i in range(1, 8)}
