#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The route stage, the fallback layer, retry's RetryExhausted and a shared breaker, composed as the wiring will."""

from __future__ import annotations

import asyncio
import json

import pytest
from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer
from mas.library.standard.plugins.layers.fallback import FallbackLayer
from mas.library.standard.plugins.layers.retry import RetryLayer
from mas.library.standard.plugins.routing.route_table import StandardRouteTable
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.layers.call import CALL, Call, announce, tool_call_of
from mas.runtime.layers.compose import layer_per, split_pipeline_layers
from mas.runtime.layers.route_stage import RouteStage, route_key
from mas.runtime.reliability.classes import (
    CircuitOpenError,
    ClassifiedFailure,
    FailureClass,
    NoRoute,
    RetryExhausted,
    RouteFailed,
    RoutesExhausted,
)
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.mocks.routing import FakeProvider


class Leaf:
    """A route's stack: calls a fake provider."""

    def __init__(self, provider: FakeProvider) -> None:
        self.provider = provider

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        return EngineIoReturn(correlation_id=io.correlation_id, text=await self.provider.call(io))


def _stage(kind: str, providers: dict[str, FakeProvider], leaf=Leaf):  # noqa: ANN001, ANN202
    listings = [
        Listing(provider=p, kind=kind, names=("n",), claim="explicit", priority=100 - i)
        for i, p in enumerate(providers)
    ]
    index = StandardRouteTable().build(listings)
    return RouteStage(lambda: index, {(kind, p): leaf(fake) for p, fake in providers.items()})


def _run(layer, op: str, call: Call):  # noqa: ANN001, ANN202
    token = announce(call)
    try:
        return asyncio.run(layer.ainvoke(InvokeEngineIo(correlation_id=3, op=op)))
    finally:
        CALL.reset(token)


def test_route_keys_name_the_kind_and_the_name() -> None:
    assert route_key("llm:gpt") == ("llm", "gpt") and route_key("tool:grep") == ("tool", "grep")
    assert route_key("peer:ops") == ("agent", "ops") and route_key("llm:") is None and route_key("x:y") is None


def test_a_call_goes_to_the_best_route_and_without_fallback_its_failure_is_the_calls() -> None:
    a, b = FakeProvider("a", fail="transient"), FakeProvider("b")
    stage = _stage("llm", {"a": a, "b": b})
    with pytest.raises(RouteFailed) as caught:
        _run(stage, "LLM_CALL", Call("llm", {}, "llm:n"))
    assert caught.value.route == "a" and caught.value.failure_class is FailureClass.TRANSIENT and b.calls == []


def test_the_stage_asks_the_provider_of_a_route_for_typed_failures() -> None:
    from mas.runtime.reliability.provider_caps import typed_requested

    seen: list[bool] = []

    class Asking(Leaf):
        async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
            seen.append(typed_requested())
            return await super().ainvoke(io)

    stage = _stage("tool", {"a": FakeProvider("a")}, leaf=Asking)
    _run(stage, "TOOL_CALL", Call("tool", {}, "tool:n"))
    assert seen == [True] and typed_requested() is False


def test_fallback_over_the_stage_goes_to_the_next_route_and_stamps_the_failed_one() -> None:
    a, b = FakeProvider("a", fail="unavailable"), FakeProvider("b")
    layer = FallbackLayer.wrap(_stage("llm", {"a": a, "b": b}))
    got = _run(layer, "LLM_CALL", Call("llm", {}, "llm:n"))
    assert got.text == "b" and got.cache_events[0]["route"] == "a"


def test_a_name_nobody_serves_is_no_route_and_every_route_failing_is_exhausted() -> None:
    layer = FallbackLayer.wrap(_stage("llm", {"a": FakeProvider("a")}))
    with pytest.raises(NoRoute):
        _run(layer, "LLM_CALL", Call("llm", {}, "llm:other"))
    down = FallbackLayer.wrap(
        _stage("llm", {"a": FakeProvider("a", fail="transient"), "b": FakeProvider("b", fail="transient")})
    )
    with pytest.raises(RoutesExhausted) as caught:
        _run(down, "LLM_CALL", Call("llm", {}, "llm:n"))
    assert [f.route for f in caught.value.failures] == ["a", "b"]


def test_a_tool_that_may_not_repeat_runs_on_one_route_only() -> None:
    a, b = FakeProvider("a", fail="transient"), FakeProvider("b")
    layer = FallbackLayer.wrap(_stage("tool", {"a": a, "b": b}))
    with pytest.raises(ClassifiedFailure) as caught:
        _run(layer, "TOOL_CALL", tool_call_of("n", {}, owner=1, cid=3))
    assert caught.value.code == "TRANSIENT" and len(a.calls) == 1 and b.calls == []


def test_retry_raises_retry_exhausted_keeping_the_class_and_code_of_the_last_failure() -> None:
    p = FakeProvider("p", fail="transient")
    layer = RetryLayer.wrap(Leaf(p), {"max_attempts": 2, "backoff_s": 0, "jitter": False})
    with pytest.raises(RetryExhausted) as caught:
        _run(layer, "LLM_CALL", Call("llm", {}, "llm:n"))
    assert caught.value.attempts == 2 and caught.value.code == "TRANSIENT" and len(p.calls) == 2
    assert isinstance(caught.value.cause, ClassifiedFailure) and caught.value.failure_class is FailureClass.TRANSIENT


def test_a_failure_not_worth_a_retry_is_not_retry_exhausted() -> None:
    layer = RetryLayer.wrap(Leaf(FakeProvider("p", fail="fatal")), {"max_attempts": 3})
    with pytest.raises(ClassifiedFailure) as caught:
        _run(layer, "LLM_CALL", Call("llm", {}, "llm:n"))
    assert not isinstance(caught.value, RetryExhausted)


def test_a_shared_breaker_above_fallback_counts_one_failure_per_call_under_the_logical_name() -> None:
    down = {"a": FakeProvider("a", fail="unavailable"), "b": FakeProvider("b", fail="unavailable")}
    breaker = CircuitBreakerLayer.wrap(
        FallbackLayer.wrap(_stage("llm", down)), {"failure_threshold": 2, "reset_timeout_s": 60}
    )
    call = Call("llm", {"model": "n"}, "llm:n")
    for _ in range(2):
        with pytest.raises(RoutesExhausted):
            _run(breaker, "LLM_CALL", call)
    assert len(down["a"].calls) == 2, "the breaker counted the routes, not the calls"
    with pytest.raises(CircuitOpenError) as opened:
        _run(breaker, "LLM_CALL", call)
    assert "llm:n" in str(opened.value) and len(down["a"].calls) == 2 and opened.value.sent is False


def test_the_breaker_step_can_be_placed_shared_with_per_all() -> None:
    """A step's own ``per`` wins over the class's, so the breaker is placed shared from the manifest."""
    step = {"layer": "circuit_breaker", "for": ["llm"], "per": "all"}
    assert layer_per(step) == "all" and layer_per({"layer": "circuit_breaker"}) == "destination"
    common, per_leaf = split_pipeline_layers([step, {"layer": "retry", "for": ["llm"]}])
    assert [s["layer"] for s in common] == ["circuit_breaker"] and [s["layer"] for s in per_leaf] == ["retry"]


def test_the_version_of_the_table_is_a_stable_hash_a_run_record_can_keep() -> None:
    index = StandardRouteTable().build([Listing(provider="a", kind="llm", names=("n",))])
    assert len(index.version) == 64 and json.dumps(index.version)


async def test_a_directory_takes_more_listings_without_dropping_the_held_ones_and_refreshes_only_what_it_is_told() -> (
    None
):
    from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

    asked: list[str] = []

    def scanner(provider: str, names: tuple[str, ...]):  # noqa: ANN202
        async def scan() -> tuple[str, ...]:
            asked.append(provider)
            return names

        return scan

    directory = StandardProviderDirectory(sources=("scan",))
    directory.add([Listing("a", "llm", ("*",), claim="discovered")], {"a": scanner("a", ("m1",))})
    directory.add([Listing("b", "llm", ("*",), claim="discovered")], {"b": scanner("b", ("m2",))})
    await directory.refresh("llm", only={"b"})
    by = {item.provider: item.names for item in directory.listings("llm")}
    assert by == {"a": ("*",), "b": ("m2",)} and asked == ["b"]
    await directory.refresh("llm")
    assert asked == ["b", "a", "b"] and {i.provider: i.names for i in directory.listings("llm")}["a"] == ("m1",)


def test_the_directory_timer_is_off_unless_set_and_a_probe_marks_a_down_provider() -> None:
    import asyncio

    from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory
    from mas.runtime.contracts.provider_directory import Listing
    from mas.runtime.reliability.provider_caps import Probe

    now = [100.0]
    directory = StandardProviderDirectory.from_spec({"refresh_s": 10}, clock=lambda: now[0])
    up = [True]

    async def probe() -> Probe:
        return Probe(ok=up[0], error="" if up[0] else "refused")

    directory.declare([Listing(provider="p", kind="tool", names=("a",))], {}, {"p": probe})
    assert directory.due() is False
    now[0] += 11
    assert directory.due() is True
    up[0] = False
    assert asyncio.run(directory.probe()) == {"p": False}
    item = directory.listings()[0]
    assert item.ok is False and item.names == ("a",) and item.error.startswith("probe:")
    up[0] = True
    asyncio.run(directory.probe())
    assert directory.listings()[0].ok is True
    assert StandardProviderDirectory.from_spec({}, clock=lambda: now[0]).refresh_s is None
