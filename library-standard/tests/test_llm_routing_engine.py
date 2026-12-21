#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""LLM calls through the route stage under the shared stack of the engine, composed as a session builds them."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.layers.pipeline import PipedLLMProvider
from mas.runtime.registry.llm_provider_registry import LLMProviderRegistry
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo

_RETRY = {"layer": "retry", "params": {"max_attempts": 2, "backoff_s": 0, "jitter": False}}


class _Endpoint:
    """A provider that answers with its name, or fails as the class says while ``down``."""

    kind = "fake"

    def __init__(self, name: str, *, down: FailureClass | None = None) -> None:
        self.name, self.down, self.calls = name, down, 0

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.down is not None:
            raise ClassifiedFailure(f"{self.name} is down", failure_class=self.down, code="DOWN")
        return {"role": "assistant", "content": self.name}


def _registry(first: _Endpoint, second: _Endpoint, *, retry: bool = False) -> LLMProviderRegistry:
    """``first`` claims ``m`` in the manifest, ``second`` is the catch-all that serves it after."""
    registry = LLMProviderRegistry()
    for endpoint, claim in ((first, ["m"]), (second, "*")):
        provider = PipedLLMProvider(inner=endpoint, pipeline=[_RETRY] if retry else [])
        registry.register_provider(provider, models=claim)
    return registry


def _engine(registry: LLMProviderRegistry, steps: list[dict[str, Any]]) -> LiveLlmEngine:
    engine = LiveLlmEngine(manifest=None, use_cache=False, llm_provider=registry, model="m")
    engine.install_infra_pipeline(steps)
    return engine


def _io(n: int = 1) -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=n, op="LLM_CALL")


_FALLBACK = {"layer": "fallback", "per": "all", "for": ["llm"]}


async def test_a_user_fallback_step_per_all_moves_an_llm_call_to_the_next_route_of_its_model() -> None:
    down, up = _Endpoint("first", down=FailureClass.UNAVAILABLE), _Endpoint("second")
    ret = await _engine(_registry(down, up), [_FALLBACK]).ainvoke(_io())
    assert ret.response_kind != "ERROR" and ret.text == "second"
    assert (down.calls, up.calls) == (1, 1)
    assert [e["layer"] for e in ret.cache_events] == ["fallback"] and ret.cache_events[0]["status"] == "failed"


async def test_without_a_fallback_step_the_best_route_answers_and_its_failure_is_the_calls() -> None:
    down, up = _Endpoint("first", down=FailureClass.UNAVAILABLE), _Endpoint("second")
    ret = await _engine(_registry(down, up), []).ainvoke(_io())
    assert ret.response_kind == "ERROR" and ret.failure_code == "DOWN" and (down.calls, up.calls) == (1, 0)


async def test_a_failure_that_is_not_the_endpoints_is_not_failed_over() -> None:
    down, up = _Endpoint("first", down=FailureClass.APPLICATION), _Endpoint("second")
    ret = await _engine(_registry(down, up), [_FALLBACK]).ainvoke(_io())
    assert ret.response_kind == "ERROR" and ret.failure_code == "DOWN" and up.calls == 0


async def test_retry_then_fallback_then_a_breaker_that_opens_makes_later_calls_skip_every_route_until_the_probe() -> (
    None
):
    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer

    first = _Endpoint("first", down=FailureClass.UNAVAILABLE)
    second = _Endpoint("second", down=FailureClass.UNAVAILABLE)
    breaker = {
        "layer": "circuit_breaker",
        "per": "all",
        "for": ["llm"],
        # no priority: a shared breaker defaults above the fallback (90), so it counts the call, not each route
        "params": {"failure_threshold": 1, "reset_timeout_s": 30},
    }
    engine = _engine(_registry(first, second, retry=True), [breaker, _FALLBACK])
    layer = engine._exchange_stack
    while not isinstance(layer, CircuitBreakerLayer):
        layer = layer.inner
    now = [1000.0]
    layer._clock = lambda: now[0]

    ret = await engine.ainvoke(
        _io(1)
    )  # retry twice on each route, the fallback goes through both, the breaker sees one failure
    assert ret.response_kind == "ERROR" and (first.calls, second.calls) == (2, 2)

    for n in (2, 3):  # open: no route is asked
        ret = await engine.ainvoke(_io(n))
        assert ret.failure_code == "CIRCUIT_OPEN" and (first.calls, second.calls) == (2, 2)

    now[0] += 31  # the timer is over: one probe goes through, and the endpoints are back
    first.down = second.down = None
    ret = await engine.ainvoke(_io(4))
    assert ret.response_kind != "ERROR" and ret.text == "first" and first.calls == 3
    assert (await engine.ainvoke(_io(5))).response_kind != "ERROR"  # the probe closed the circuit


async def test_a_breaker_on_each_route_makes_the_next_calls_skip_that_route_without_asking_it() -> None:
    first = _Endpoint("first", down=FailureClass.UNAVAILABLE)
    second = _Endpoint("second")
    registry = LLMProviderRegistry()
    leaf_breaker = [{"layer": "circuit_breaker", "params": {"failure_threshold": 1, "reset_timeout_s": 30}}]
    registry.register_provider(PipedLLMProvider(inner=first, pipeline=leaf_breaker), models=["m"])
    registry.register_provider(PipedLLMProvider(inner=second, pipeline=[]), models="*")
    engine = _engine(registry, [_FALLBACK])
    assert (await engine.ainvoke(_io(1))).text == "second" and first.calls == 1
    for n in (2, 3):
        assert (await engine.ainvoke(_io(n))).text == "second"
    assert first.calls == 1  # the open route is skipped by its own breaker: the provider is not asked again


async def test_a_shared_breaker_given_a_priority_under_the_fallback_is_refused_when_the_pipeline_is_built() -> None:
    from mas.runtime.layers.compose import LayerOrderError

    breaker = {"layer": "circuit_breaker", "per": "all", "for": ["llm"], "priority": 60}
    with pytest.raises(LayerOrderError, match="must sit above 'fallback'"):
        _engine(_registry(_Endpoint("first"), _Endpoint("second")), [breaker, _FALLBACK])
