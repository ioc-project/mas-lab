#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import logging
from dataclasses import dataclass

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.deprecation import reset_deprecation_warnings
from mas.runtime.layers.compose import wrap_call_stack
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.reliability.classes import CircuitOpenError, ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

from .conformance import assert_layer_conformance


@dataclass
class _Inner(Lifecycle):
    calls: int = 0
    started: int = 0
    stopped: int = 0

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        self.calls += 1
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="MODEL_TEXT",
            next_step="STOP",
            text="ok",
        )

    def exchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return "inner"

    def capabilities(self) -> dict[str, bool]:
        return {"inner": True}

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


async def test_retry_layer_conformance() -> None:
    from mas.library.standard.plugins.infra.llm_cache import LlmCacheMiddleware
    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer
    from mas.library.standard.plugins.layers.retry import RetryLayer

    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")
    await assert_layer_conformance(RetryLayer, io)
    await assert_layer_conformance(CircuitBreakerLayer, io)
    await assert_layer_conformance(lambda: LlmCacheMiddleware(inner=None, allow_read=False, allow_write=False), io)


def _retry_on_provider(provider: object):
    from mas.library.standard.plugins.layers.retry import RetryLayer

    current: object | None = getattr(provider, "_stack", provider)
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, RetryLayer):
            return current.policy
        try:
            current = current.inner
        except AttributeError:
            current = None
    raise AssertionError("retry layer missing from wrapped provider")


def _chain_names(root: object) -> list[str]:
    names: list[str] = []
    current: object | None = root
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        names.append(type(current).__name__)
        nxt_stack = None
        nxt_inner = None
        try:
            nxt_stack = current._stack
        except AttributeError:
            pass
        try:
            nxt_inner = current.inner
        except AttributeError:
            pass
        current = nxt_stack if nxt_stack is not None else nxt_inner
    return names


def test_default_llm_and_tool_retry_with_no_manifest() -> None:
    engine = LiveLlmEngine(use_cache=False)
    assert engine._tool_stack is not None
    assert "RetryLayer" in _chain_names(engine._tool_stack)
    assert "RetryLayer" in _chain_names(engine.llm_provider)


async def test_breaker_opens_and_half_opens() -> None:
    from mas.library.standard.plugins.layers.circuit_breaker import CircuitBreakerLayer

    class Boom(_Inner):
        async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
            self.calls += 1
            raise ClassifiedFailure("down", failure_class=FailureClass.UNAVAILABLE, code="UNAVAILABLE")

    inner = Boom()
    layer = CircuitBreakerLayer.wrap(
        inner,
        {"failure_threshold": 1, "reset_timeout_s": 30, "on": ["unavailable"]},
        call_kinds=("llm",),
    )
    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")
    with pytest.raises(ClassifiedFailure):
        await layer.ainvoke(io)
    with pytest.raises(CircuitOpenError):
        await layer.ainvoke(io)
    now = {"t": 100.0}
    inner2 = Boom()
    layer2 = CircuitBreakerLayer(
        inner=inner2,
        clock=lambda: now["t"],
        failure_threshold=1,
        reset_timeout_s=30,
        on=["unavailable"],
    )
    with pytest.raises(ClassifiedFailure):
        await layer2.ainvoke(io)
    with pytest.raises(CircuitOpenError):
        await layer2.ainvoke(io)
    now["t"] = 131.0
    with pytest.raises(ClassifiedFailure):
        await layer2.ainvoke(io)
    assert inner2.calls == 2


async def test_cache_hit_skips_inner(tmp_path) -> None:
    from mas.library.standard.plugins.infra.fault_inject import FaultInjectMiddleware
    from mas.library.standard.plugins.infra.llm_cache import LlmCacheMiddleware

    inner = _Inner()
    probe = FaultInjectMiddleware.wrap(inner, {"rate": 0.0, "seed": 1}, call_kinds=("llm",))
    cache = LlmCacheMiddleware.wrap(
        probe,
        {"cache_path": str(tmp_path / "c.json"), "allow_read": True, "allow_write": True},
        call_kinds=("llm",),
    )
    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")
    await cache.ainvoke(io)
    await cache.ainvoke(io)
    assert inner.calls == 1


def test_spec_control_retry_forwards(caplog: pytest.LogCaptureFixture) -> None:
    from mas.runtime.layers.compose import layer_id
    from mas.runtime.layers.control import pipeline_from_agent_spec

    reset_deprecation_warnings()
    caplog.set_level(logging.WARNING)
    steps = pipeline_from_agent_spec(
        {"control": {"retry": {"llm": {"max_attempts": 7}}}},
        [],
        kind="llm",
    )
    retry = next(step for step in steps if layer_id(step) == "retry")
    assert retry["params"]["max_attempts"] == 7
    assert "Set as spec.control.retry" in caplog.text
    pipeline_from_agent_spec({"control": {"retry": {"llm": {"max_attempts": 7}}}}, [], kind="llm")
    assert caplog.text.count("Set as spec.control.retry") == 1


def test_spec_control_circuit_breaker_forwards(caplog: pytest.LogCaptureFixture) -> None:
    from mas.runtime.layers.compose import layer_id
    from mas.runtime.layers.control import pipeline_from_agent_spec

    caplog.set_level(logging.WARNING)
    steps = pipeline_from_agent_spec(
        {"control": {"circuit_breaker": {"failure_threshold": 3, "reset_timeout_s": 10, "on": ["unavailable"]}}},
        [],
        kind="llm",
    )
    breaker = next(step for step in steps if layer_id(step) == "circuit_breaker")
    assert breaker["params"]["failure_threshold"] == 3
    assert "Set as spec.control.circuit_breaker" in caplog.text
    pipeline_from_agent_spec(
        {"control": {"circuit_breaker": {"failure_threshold": 3}}},
        [],
        kind="llm",
    )
    assert caplog.text.count("Set as spec.control.circuit_breaker") == 1


def test_explicit_pipeline_retry_is_not_clobbered_by_overlay() -> None:
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    provider = llm_providers_from_manifest(
        None,
        llm_proxy={
            "api_base": "https://x.example/v1",
            "api_key": {"secret": "x"},
            "pipeline": [
                {
                    "layer": "retry",
                    "for": ["llm"],
                    "per": "destination",
                    "params": {"max_attempts": 8, "backoff_s": 0, "jitter": False, "retry_on": ["unavailable"]},
                }
            ],
        },
        retry_overlay={
            "max_attempts": 4,
            "backoff_s": 0.5,
            "backoff_multiplier": 2.0,
            "jitter": True,
            "retry_on": ["transient", "unavailable"],
            "require_idempotent": False,
        },
    )
    policy = _retry_on_provider(provider)
    assert policy.max_attempts == 8
    assert policy.backoff_s == 0
    assert policy.jitter is False


def test_explicit_pipeline_retry_wins_over_overlay() -> None:
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    provider = llm_providers_from_manifest(
        None,
        llm_proxy={
            "api_base": "https://x.example/v1",
            "api_key": {"secret": "x"},
            "pipeline": [
                {
                    "layer": "retry",
                    "for": ["llm"],
                    "per": "destination",
                    "params": {"max_attempts": 8, "backoff_s": 0, "jitter": False},
                }
            ],
        },
        retry_overlay={"max_attempts": 6, "backoff_s": 0.05, "jitter": False},
    )
    policy = _retry_on_provider(provider)
    assert policy.max_attempts == 8
    assert policy.backoff_s == 0


def test_default_retry_takes_overlay_when_pipeline_omits_retry() -> None:
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    provider = llm_providers_from_manifest(
        None,
        llm_proxy={"api_base": "https://x.example/v1", "api_key": {"secret": "x"}},
        retry_overlay={"max_attempts": 6, "backoff_s": 0.05, "jitter": False},
    )
    policy = _retry_on_provider(provider)
    assert policy.max_attempts == 6
    assert policy.backoff_s == 0.05
    assert policy.jitter is False


def test_yaml_from_defaults_stamp_cannot_open_explicit_retry() -> None:
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    provider = llm_providers_from_manifest(
        None,
        llm_proxy={
            "api_base": "https://x.example/v1",
            "api_key": {"secret": "x"},
            "pipeline": [
                {
                    "layer": "retry",
                    "for": ["llm"],
                    "per": "destination",
                    "_from_defaults": True,
                    "params": {"max_attempts": 8, "backoff_s": 0, "jitter": False},
                }
            ],
        },
        retry_overlay={"max_attempts": 6, "backoff_s": 0.05, "jitter": False},
    )
    policy = _retry_on_provider(provider)
    assert policy.max_attempts == 8
    assert policy.backoff_s == 0


def test_spec_control_retry_wins_over_overlay() -> None:
    from mas.library.standard.lib.llm.providers import llm_providers_from_manifest

    provider = llm_providers_from_manifest(
        {"spec": {"control": {"retry": {"llm": {"max_attempts": 7}}}}},
        llm_proxy={"api_base": "https://x.example/v1", "api_key": {"secret": "x"}},
        retry_overlay={"max_attempts": 6, "jitter": False},
    )
    assert _retry_on_provider(provider).max_attempts == 7


def test_wrap_call_stack_starts_inner_once() -> None:
    inner = _Inner()
    stack = wrap_call_stack(
        inner,
        [{"layer": "retry", "params": {"max_attempts": 1, "backoff_s": 0, "jitter": False}}],
    )
    assert inner.started == 1
    stack.stop()
    assert inner.stopped == 1


def test_engine_stop_reaches_tool_stack() -> None:
    engine = LiveLlmEngine(use_cache=False)
    inner = _Inner()
    engine._tool_stack = wrap_call_stack(
        inner,
        [{"layer": "retry", "params": {"max_attempts": 1, "backoff_s": 0, "jitter": False}}],
    )
    assert inner.started == 1
    engine.stop()
    assert inner.stopped == 1


def test_fault_inject_seeded_draws_are_identical() -> None:
    from mas.library.standard.plugins.infra.fault_inject import FaultInjectMiddleware

    a = FaultInjectMiddleware.wrap(_Inner(), {"rate": 0.5, "seed": 11}, call_kinds=("llm",))
    b = FaultInjectMiddleware.wrap(_Inner(), {"rate": 0.5, "seed": 11}, call_kinds=("llm",))
    assert [a._draw() for _ in range(16)] == [b._draw() for _ in range(16)]


def test_factory_does_not_copy_an_api_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.standard.lib.llm.providers import apply_llm_endpoint_defaults
    from mas.runtime.registry.llm_provider_registry import instantiate_llm_provider
    from mas.runtime.secrets.ref import SecretRef

    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    spec = apply_llm_endpoint_defaults({"kind": "openai"}, {"api_base": "https://x.example/v1"})
    assert spec.get("api_key") != "from-env"
    assert instantiate_llm_provider("openai", spec).api_key is None
    assert instantiate_llm_provider("openai", {}).api_key == SecretRef(name="openai")
    held = apply_llm_endpoint_defaults(
        {"kind": "openai", "api_key": {"secret": "custom"}},
        {"api_base": "https://x.example/v1"},
    )
    assert held["api_key"] == {"secret": "custom"}
