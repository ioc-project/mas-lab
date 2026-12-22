# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Call layers shipped by library-standard: the breaker around calls, retry, impair, and the lifecycle base."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest
from mas.library.standard.lib.stack import Envelope
from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.library.standard.lib.stack.errors import StackError, StackSendError
from mas.library.standard.lib.stack.handle import normalize_layers
from mas.library.standard.plugins.layers.circuit_breaker import BreakerPolicy, CircuitBreakerLayer
from mas.library.standard.plugins.layers.retry import RetryLayer
from mas.library.standard.plugins.stack.impair import (
    CorruptLayer,
    DelayLayer,
    DropLayer,
    FailLayer,
    ReplayLayer,
)
from mas.runtime.layers.call import CALL, announce, tool_call_of
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.layers.probe import ToolProber
from mas.runtime.layers.state import MemorySpecPort
from mas.runtime.reliability.classes import CircuitOpenError, ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn
from mas.testkit.mocks.layer import MockLower


def _llm() -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=1, op="LLM_CALL")


def _tool() -> InvokeEngineIo:
    return InvokeEngineIo(correlation_id=1, op="TOOL_CALL")


def _ok(io: InvokeEngineIo) -> EngineIoReturn:
    return EngineIoReturn(correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="STOP", text="ok")


def _down(message: str = "down") -> ClassifiedFailure:
    return ClassifiedFailure(message, failure_class=FailureClass.UNAVAILABLE)


class _Body(Lifecycle, ToolProber):
    """The bottom of a call chain: answers, can be made to fail, and can run a tool outside the turn."""

    owns_call_identity = True
    api_base = "http://llm.test"
    model = "m"
    ctx = None

    def __init__(self, *, fail: bool = False, probe_fails: bool = False) -> None:
        self.fail = fail
        self.probe_fails = probe_fails
        self.calls = 0
        self.probed: list[tuple[str, dict[str, Any]]] = []
        self.ticks = 0
        self.log: list[str] = []

    def bind(self, inner: object) -> None:
        return None

    def start(self) -> None:
        self.log.append("start")

    def stop(self) -> None:
        self.log.append("stop")

    async def atick(self) -> None:
        self.ticks += 1

    def capabilities(self) -> dict[str, bool]:
        return {"body": True}

    def exchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return ""

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        self.calls += 1
        if self.fail:
            raise _down()
        return _ok(io)

    async def aprobe_tool(self, name: str, arguments: Mapping[str, Any]) -> None:
        self.probed.append((name, dict(arguments)))
        if self.probe_fails:
            raise _down("still down")


class _Previewing:
    def __init__(self, text: str) -> None:
        self.text = text

    def exchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return self.text


class _Port(MemorySpecPort):
    """A port over a running spec that lists a probe-able tool, and records what is taken away and put back."""

    def __init__(self, probe: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.probe = probe
        self.disabled: list[str] = []
        self.enabled: list[str] = []

    def tool_probe(self, name: str) -> dict[str, Any] | None:
        return self.probe

    def disable_tool(self, name: str, *, by: str, reason: str) -> bool:
        self.disabled.append(name)
        return True

    def enable_tool(self, name: str, *, by: str, reason: str) -> bool:
        self.enabled.append(name)
        return True


# ── circuit breaker ──────────────────────────────────────────────────────────


async def test_breaker_lets_calls_through_then_fails_fast_and_async_agrees() -> None:
    body = _Body(fail=True)
    layer = CircuitBreakerLayer.wrap(body, {"failure_threshold": 2, "reset_timeout_s": 30}, call_kinds=("llm",))
    for _ in range(2):
        with pytest.raises(ClassifiedFailure):
            await layer.ainvoke(_llm())
    with pytest.raises(CircuitOpenError):
        await layer.ainvoke(_llm())
    with pytest.raises(CircuitOpenError):
        await layer.ainvoke(_llm())
    assert body.calls == 2
    assert layer.enabled and layer.failure_threshold == 2 and layer.reset_timeout_s == 30
    assert layer.on == (FailureClass.UNAVAILABLE,)


def test_breaker_async_failures_and_successes_are_recorded() -> None:
    layer = CircuitBreakerLayer(inner=_Body(fail=True), failure_threshold=1, reset_timeout_s=30)
    with pytest.raises(ClassifiedFailure):
        asyncio.run(layer.ainvoke(_llm()))
    assert layer.is_open("llm:http://llm.test")
    healthy = CircuitBreakerLayer(inner=_Body(), failure_threshold=1)
    assert asyncio.run(healthy.ainvoke(_llm())).text == "ok"


async def test_breaker_passes_other_kinds_and_nameless_tools_through() -> None:
    body = _Body(fail=True)
    layer = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=30)
    layer.call_kinds = ("llm",)
    with pytest.raises(ClassifiedFailure):
        await layer.ainvoke(_tool())  # not a kind this layer wraps
    with pytest.raises(ClassifiedFailure):
        await layer.ainvoke(_tool())
    both = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=30)
    for _ in range(2):  # no tool announced: no target, so no breaker opens
        with pytest.raises(ClassifiedFailure):
            await both.ainvoke(_tool())
    with pytest.raises(ClassifiedFailure):
        await both.ainvoke(_tool())


async def test_breaker_reports_itself_in_the_exchange_preview() -> None:
    assert (
        await CircuitBreakerLayer(inner=_Previewing("below")).aexchange_preview("LLM_CALL")
    ) == "[circuit_breaker]\nbelow"
    assert (await CircuitBreakerLayer(inner=_Previewing("")).aexchange_preview("LLM_CALL")) == "[circuit_breaker]"


def test_breaker_takes_its_classes_from_on_and_defaults_to_unavailable() -> None:
    assert BreakerPolicy.from_mapping({"on": ["transient"]}).on == (FailureClass.TRANSIENT,)
    assert BreakerPolicy.from_mapping({"on": []}).on == (FailureClass.UNAVAILABLE,)
    assert BreakerPolicy.from_mapping(None).on == (FailureClass.UNAVAILABLE,)


def test_only_a_failed_probe_opens_the_circuit_for_a_class_outside_on() -> None:
    policy = BreakerPolicy(failure_threshold=1, reset_timeout_s=10)
    opened = policy.after_failure({}, "t", FailureClass.UNAVAILABLE, 100.0)
    assert policy.after_failure(opened, "t", FailureClass.TRANSIENT, 101.0) == opened
    probing = policy.admit(opened, "t", 111.0)
    assert policy.after_failure(probing, "t", FailureClass.TRANSIENT, 112.0)["opened_at"] == 112.0
    off = BreakerPolicy(enabled=False)
    assert off.admit({"opened_at": 1.0}, "t", 2.0) == {"opened_at": 1.0}
    assert off.after_failure({}, "t", FailureClass.UNAVAILABLE, 1.0) == {}


async def test_an_opened_tool_with_a_probe_leaves_the_spec_and_comes_back_when_the_probe_passes() -> None:
    now = {"t": 1000.0}
    body = _Body()
    port = _Port(probe={"q": "ping"})
    layer = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=30, clock=lambda: now["t"])
    layer._port = lambda: port  # type: ignore[method-assign]
    layer.record_failure("tool:lookup", FailureClass.UNAVAILABLE, port)
    assert port.disabled == ["lookup"]
    await layer.atick()  # not yet due
    assert body.probed == []
    now["t"] = 1031.0
    await layer.atick()
    assert body.probed == [("lookup", {"q": "ping"})]
    assert port.enabled == ["lookup"]
    assert port.read("circuit_breaker", "tool:lookup") == {}
    assert body.ticks >= 2  # the layer ticks the body below it as well


async def test_a_probe_that_fails_keeps_the_tool_out_and_waits_another_timeout() -> None:
    now = {"t": 1000.0}
    body = _Body(probe_fails=True)
    port = _Port(probe={})
    layer = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=30, clock=lambda: now["t"])
    layer._port = lambda: port  # type: ignore[method-assign]
    layer.record_failure("tool:lookup", FailureClass.UNAVAILABLE, port)
    now["t"] = 1031.0
    await layer.atick()
    assert port.enabled == []
    assert port.read("circuit_breaker", "tool:lookup")["opened_at"] == 1031.0
    now["t"] = 1040.0
    await layer.atick()
    assert len(body.probed) == 1  # not due again yet


async def test_tick_skips_what_it_cannot_probe() -> None:
    now = {"t": 2000.0}
    port = _Port(probe=None)  # the spec declares no probe for this tool
    body = _Body()
    layer = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=1, clock=lambda: now["t"])
    layer._port = lambda: port  # type: ignore[method-assign]
    layer.record_failure("tool:plain", FailureClass.UNAVAILABLE, port)
    layer.record_failure("llm:x", FailureClass.UNAVAILABLE, port)
    assert port.disabled == []  # no probe, so the tool stays offered
    now["t"] = 2010.0
    await layer.atick()
    assert body.probed == []
    no_prober = CircuitBreakerLayer(inner=_Previewing(""), failure_threshold=1, clock=lambda: now["t"])
    no_prober._port = lambda: port  # type: ignore[method-assign]
    await no_prober.atick()
    llm_only = CircuitBreakerLayer(inner=body, failure_threshold=1)
    llm_only.call_kinds = ("llm",)
    await llm_only.atick()
    await CircuitBreakerLayer(inner=body, enabled=False).atick()


async def test_a_tool_call_that_keeps_failing_is_recorded_under_its_name() -> None:
    layer = CircuitBreakerLayer(inner=_Body(fail=True), failure_threshold=1, reset_timeout_s=30)
    token = announce(tool_call_of("lookup", {}, owner=1, cid=0))
    try:
        with pytest.raises(ClassifiedFailure):
            await layer.ainvoke(_tool())
        with pytest.raises(CircuitOpenError):
            await layer.ainvoke(_tool())
    finally:
        CALL.reset(token)
    assert layer.is_open("tool:lookup")


# ── lifecycle base ───────────────────────────────────────────────────────────


async def test_layer_lifecycle_binds_starts_and_stops_once_and_merges_capabilities() -> None:
    body = _Body()

    class Mine(LayerLifecycle):
        def own_capabilities(self) -> dict[str, bool]:
            return {"mine": True}

    layer = Mine()
    layer.bind(body)
    layer.start()
    layer.start()
    layer.stop()
    layer.stop()
    await layer.atick()
    assert body.log == ["start", "stop"] and body.ticks == 1
    assert layer.capabilities() == {"body": True, "mine": True}
    assert LayerLifecycle().own_capabilities() == {}
    bare = LayerLifecycle()
    bare.inner = object()
    assert bare.capabilities() == {}


# ── retry ────────────────────────────────────────────────────────────────────


async def test_retry_layer_wraps_previews_and_passes_other_kinds_through() -> None:
    body = _Body()
    layer = RetryLayer.wrap(body, {"max_attempts": 2, "backoff_s": 0, "jitter": False}, call_kinds=("llm",))
    assert layer.call_kinds == ("llm",)
    assert (await layer.aexchange_preview("LLM_CALL")) == "[retry max_attempts=2]"
    assert (await layer.ainvoke(_tool())).text == "ok"  # a tool call is not this layer's kind
    assert (await layer.ainvoke(_tool())).text == "ok"
    assert (await layer.ainvoke(_llm())).text == "ok"
    assert (await RetryLayer(inner=_Previewing("below")).aexchange_preview("LLM_CALL")).endswith("below")


# ── impair layers ────────────────────────────────────────────────────────────


def _bound(layer: Any) -> tuple[Any, MockLower]:
    lower = MockLower()
    layer.bind(lower)
    return layer, lower


async def test_impair_layers_act_on_a_send() -> None:
    layer, _ = _bound(DropLayer(probability=1.0))
    with pytest.raises(StackSendError):
        await layer.asend(Envelope(payload="x"))
    layer, _ = _bound(FailLayer(message="boom"))
    with pytest.raises(StackSendError, match="boom"):
        await layer.asend(Envelope(payload="x"))
    layer, lower = _bound(CorruptLayer(suffix="!"))
    await layer.asend(Envelope(payload="a"))
    await layer.asend(Envelope(payload=b"b"))
    await layer.asend(Envelope(payload=3))
    assert [e.payload for e in lower.seen] == ["a!", b"b!", 3]
    layer, lower = _bound(ReplayLayer(times=3))
    await layer.asend(Envelope(payload="x"))
    assert len(lower.seen) == 3
    layer, lower = _bound(DelayLayer(ms=1))
    await layer.asend(Envelope(payload="x"))
    assert len(lower.seen) == 1


async def test_impair_layers_act_on_llm_calls_and_honour_call_kinds() -> None:
    body = _Body()
    drop = DropLayer(probability=1.0)
    drop.bind(body)
    with pytest.raises(StackSendError):
        await drop.ainvoke(_llm())
    with pytest.raises(StackSendError):
        await drop.ainvoke(_llm())
    drop.call_kinds = ("tool",)
    assert (await drop.ainvoke(_llm())).text == "ok"  # an llm call is not a kind this layer wraps
    assert (await drop.ainvoke(_llm())).text == "ok"
    delay = DelayLayer(seconds=0)
    delay.bind(body)
    assert (await delay.ainvoke(_llm())).text == "ok"
    assert (await delay.ainvoke(_llm())).text == "ok"
    replay = ReplayLayer(times=2)
    replay.bind(body)
    replay.call_kinds = ("llm",)
    before = body.calls
    await replay.ainvoke(_llm())
    assert body.calls == before + 2
    assert (await replay.ainvoke(_llm())).text == "ok"


def test_impair_layers_refuse_bad_params_and_report_capabilities() -> None:
    for bad in (0, 33, True, "x", 2.5):
        with pytest.raises(ValueError):
            ReplayLayer(times=bad)
    with pytest.raises(ValueError):
        DropLayer(probability=2)
    with pytest.raises(ValueError):
        DelayLayer(seconds=1, ms=1)
    with pytest.raises(ValueError):
        FailLayer(nonsense=1)
    layer = DelayLayer(seconds=0)
    layer.bind(_Body())
    assert layer.capabilities().get("body") is True
    layer.start()
    layer.stop()
    assert DelayLayer.wrap(_Body(), {"seconds": 0}, call_kinds=("llm",)).call_kinds == ("llm",)


def test_impair_delay_defaults() -> None:
    assert DelayLayer()._delay_s() == 0.05
    assert DelayLayer(ms=20)._delay_s() == 0.02


# ── layer entries ────────────────────────────────────────────────────────────


def test_a_layer_entry_keeps_its_priority_and_per() -> None:
    assert normalize_layers([{"layer": "retry", "priority": 5, "per": "all", "params": {"a": 1}}]) == [
        {"type": "retry", "params": {"a": 1}, "priority": 5, "per": "all"}
    ]
    with pytest.raises(StackError):
        normalize_layers([{"type": "x", "bogus": 1}])


class _Endpoint(_Body):
    """A body whose endpoint can say, through its own health check, whether it answers."""

    def __init__(self, *, alive: bool, fail: bool = False) -> None:
        super().__init__(fail=fail)
        self.alive = alive
        self.probes = 0

    async def probe(self) -> Any:
        from mas.runtime.reliability.provider_caps import Probe

        self.probes += 1
        return Probe(ok=self.alive, error="" if self.alive else "refused")


def _tripped(body: _Body, **params: Any) -> tuple[CircuitBreakerLayer, dict[str, float]]:
    now = {"t": 1000.0}
    layer = CircuitBreakerLayer(inner=body, failure_threshold=1, reset_timeout_s=30, clock=lambda: now["t"], **params)
    with pytest.raises(ClassifiedFailure):
        asyncio.run(layer.ainvoke(_llm()))
    now["t"] = 1031.0
    return layer, now


def test_a_breaker_that_probes_holds_the_half_open_call_while_the_endpoint_is_down() -> None:
    body = _Endpoint(alive=False, fail=True)
    layer, now = _tripped(body, probe=True)
    calls = body.calls
    with pytest.raises(CircuitOpenError):
        asyncio.run(layer.ainvoke(_llm()))
    assert body.probes == 1 and body.calls == calls, "a real call was sent to an endpoint whose probe failed"
    assert layer.is_open("llm:http://llm.test")
    now["t"] = 1040.0  # the circuit was opened again at 1031: it is still waiting out another timeout
    with pytest.raises(CircuitOpenError):
        asyncio.run(layer.ainvoke(_llm()))
    assert body.probes == 1
    body.alive, body.fail = True, False
    now["t"] = 1062.0
    assert asyncio.run(layer.ainvoke(_llm())).text == "ok"
    assert body.probes == 2 and not layer.is_open("llm:http://llm.test")


def test_a_breaker_does_not_probe_unless_asked_or_when_the_provider_cannot() -> None:
    body = _Endpoint(alive=False, fail=True)
    layer, _ = _tripped(body)  # probe is off by default: the call is the trial
    with pytest.raises(ClassifiedFailure):
        asyncio.run(layer.ainvoke(_llm()))
    assert body.probes == 0
    plain = _Body(fail=True)
    layer, _ = _tripped(plain, probe=True)  # no probe on the provider: the call is the trial
    with pytest.raises(ClassifiedFailure):
        asyncio.run(layer.ainvoke(_llm()))
    assert plain.calls == 2
