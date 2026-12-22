#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The opt-in timeout layer: one attempt of a call is bounded, and a late one fails as a typed transient failure."""

from __future__ import annotations

import asyncio

import pytest
from mas.library.standard.plugins.layers.timeout import TimeoutLayer
from mas.runtime.layers.call import CALL, announce, send_call_of
from mas.runtime.layers.compose import layer_call_kinds, layer_priority, wrap_call_stack
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


class _Slow:
    def __init__(self, delay: float) -> None:
        self.delay = delay

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        await asyncio.sleep(self.delay)
        return EngineIoReturn(correlation_id=io.correlation_id, text="late")


def _io(op: str = "LLM_CALL") -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=1, op=op)


async def test_a_call_that_answers_in_time_is_untouched() -> None:
    layer = TimeoutLayer.wrap(_Slow(0.0), {"timeout_s": 5})
    assert (await layer.ainvoke(_io())).text == "late"


async def test_a_late_call_fails_as_a_transient_timeout_of_its_target() -> None:
    layer = TimeoutLayer.wrap(_Slow(5), {"timeout_s": 0.05})
    with pytest.raises(ClassifiedFailure) as raised:
        await layer.ainvoke(_io())
    assert raised.value.failure_class is FailureClass.TRANSIENT and raised.value.code == "TIMEOUT"


async def test_a_shorter_deadline_the_call_announced_wins_and_a_send_is_bounded_too() -> None:
    layer = TimeoutLayer.wrap(_Slow(5), {"timeout_s": 60})
    token = announce(send_call_of("bob", {}, deadline_s=0.05))
    try:
        with pytest.raises(ClassifiedFailure, match="peer:bob"):
            await layer.ainvoke(_io("TRANSPORT_MSG"))
    finally:
        CALL.reset(token)


async def test_a_kind_the_layer_is_not_for_is_not_bounded() -> None:
    layer = TimeoutLayer.wrap(_Slow(0.1), {"timeout_s": 0.01}, call_kinds=("tool",))
    assert (await layer.ainvoke(_io("LLM_CALL"))).text == "late"


@pytest.mark.parametrize("bad", [None, 0, -1, True, "5"])
def test_the_deadline_must_be_a_positive_number(bad) -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        TimeoutLayer.wrap(_Slow(0), {"timeout_s": bad})


async def test_it_is_a_registered_layer_for_all_three_kinds_under_retry_and_the_breaker() -> None:
    step = {"layer": "timeout", "params": {"timeout_s": 0.05}}
    assert layer_call_kinds(step) == ("llm", "tool", "send")
    assert 50 < layer_priority(step) < 60  # inside the breaker (60), outside the health probe (50)
    with pytest.raises(ClassifiedFailure):
        await wrap_call_stack(_Slow(5), [step]).ainvoke(_io())


def test_the_call_layer_kit_holds_for_it() -> None:
    from mas.runtime.registry import get_registry
    from mas.testkit.contracts.call_layer import CallLayerSubject, run_invariants

    cls = get_registry().resolve_by_type("layer", "timeout").load_class()
    rows = run_invariants(CallLayerSubject(cls, "timeout"))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []
    assert TimeoutLayer.wrap(_Slow(0), {}).timeout_s == 30.0
