#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The shadow run: the scheduler spec is asked about every step the kernel takes (off unless asked for)."""

from __future__ import annotations

import pytest
from mas.runtime.kernel import shadow
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived

VERIFY = KernelConfig(verify_machines=True)  # what `engine.verify_machines: true` of a RuntimeEngine spec gives


@pytest.fixture
def on():
    shadow.CHECKED[0] = 0
    shadow.JUDGED_BY.clear()
    yield


def test_it_is_off_unless_the_spec_asks_for_it() -> None:
    old = shadow.set_shadow(False)  # a run with --verify-machines has it on for everything
    try:
        assert not shadow.enabled(KernelConfig())
        assert shadow.enabled(VERIFY)
    finally:
        shadow.set_shadow(old)


def test_the_runtime_engine_spec_sets_it() -> None:
    from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel, normalize_runtime_engine_spec

    spec = {"engine": {"verify_machines": True, "machine_events": ["dp_scheduler", "activation"]}}
    cfg = apply_runtime_engine_to_kernel(KernelConfig(), normalize_runtime_engine_spec(spec))
    assert cfg.verify_machines is True
    assert cfg.machine_events == ("dp_scheduler", "activation")


def test_a_whole_react_turn_is_a_path_of_the_spec(on) -> None:
    kernel = RuntimeKernel(config=VERIFY)
    kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    kernel.transition(CtxAssemblyComplete())
    cid = kernel.q.outbound_waits[0].correlation_id
    kernel.transition(EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="done"))
    assert shadow.CHECKED[0] == 3


def test_a_step_the_spec_does_not_allow_is_reported(on) -> None:
    from mas.runtime.schema.egress import RequestCtxAssembly
    from mas.runtime.schema.ingress import LifecyclePause

    kernel = RuntimeKernel(config=VERIFY)
    kernel.transition(LifecyclePause())
    paused = shadow.project(kernel.q)
    event = UserInputReceived(user_turn_id="t1", text="hi")
    with pytest.raises(shadow.ShadowMismatch, match="the spec dp_scheduler allows .*user"):
        shadow.check(paused, event, [RequestCtxAssembly()], kernel.q, kernel.plugin)  # a paused kernel starts nothing


def test_a_step_of_another_pattern_is_judged_by_the_laws_every_pattern_keeps(on) -> None:
    from mas.runtime.kernel.state import DpState
    from mas.runtime.schema.egress import RequestCtxAssembly
    from mas.runtime.schema.ingress import LifecyclePause

    kernel = RuntimeKernel(config=VERIFY)
    before = shadow.project(kernel.q)
    kernel.q.dp = DpState.CTX_BUILD
    event = UserInputReceived(user_turn_id="t", text="x")
    shadow.check(before, event, [RequestCtxAssembly()], kernel.q, object())  # a start is a start
    assert shadow.JUDGED_BY == {"dp_laws": 1}
    kernel.q.dp = DpState.IDLE
    kernel.transition(LifecyclePause())
    paused = shadow.project(kernel.q)
    with pytest.raises(shadow.ShadowMismatch, match="dp_laws"):  # a paused kernel starts nothing, whatever its pattern
        shadow.check(paused, event, [RequestCtxAssembly()], kernel.q, object())


def test_set_shadow_returns_the_old_setting() -> None:
    old = shadow.set_shadow(True)
    try:
        assert shadow.enabled(KernelConfig())
        assert shadow.set_shadow(old) is True
    finally:
        shadow.set_shadow(old)
    assert shadow.enabled(KernelConfig()) is old


def _q(ops=(), batch=False, queued=(), holds=None):
    from types import SimpleNamespace as NS

    return NS(
        outbound_waits=[NS(op=o) for o in ops],
        parallel_tool_batch=batch,
        pending_tools_by_cid={},
        queued_tools=list(queued),
        hitl_holds=holds or {},
        dp=NS(value="IDLE"),
        ctrl=NS(value="RUNNING"),
    )


def test_the_spec_does_not_look_where_the_kernel_has_several_calls_or_a_parked_result() -> None:
    from types import SimpleNamespace as NS

    assert shadow._exact(_q(ops=("TOOL_CALL", "TOOL_CALL"))) is None
    assert shadow._exact(_q(batch=True)) is None
    assert shadow._exact(_q(holds={"h": NS(is_ingress=True, deferred=None)})) is None
    assert shadow._exact(_q()) == ("IDLE", "none", "none", "running")


def test_a_lifecycle_step_must_say_exactly_what_the_spec_says() -> None:
    assert shadow._same_output("a", "a", True)
    assert not shadow._same_output("a", "b", True)
    assert shadow._same_output("none", "noop", False)


def test_an_event_no_spec_has_a_move_for_is_a_mismatch_not_a_skip() -> None:
    class Unknown:
        pass

    kernel = RuntimeKernel(config=VERIFY)
    idle = shadow.project(kernel.q)
    with pytest.raises(shadow.ShadowMismatch, match="Unknown"):
        shadow.check(idle, Unknown(), [], kernel.q, object())
