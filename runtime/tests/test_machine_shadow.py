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
    yield


def test_it_is_off_unless_the_spec_asks_for_it() -> None:
    assert not shadow.enabled(KernelConfig())
    assert shadow.enabled(VERIFY)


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
    kernel = RuntimeKernel(config=VERIFY)
    idle = shadow.project(kernel.q)
    event = UserInputReceived(user_turn_id="t1", text="hi")
    with pytest.raises(shadow.ShadowMismatch, match="the spec dp_scheduler allows: user"):
        shadow.check(idle, event, [], kernel.q, kernel.plugin)  # the kernel said nothing: the spec says ask_ctx


class _HoldsTheModelCall:
    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        from mas.runtime.kernel.coupling import GovDecision

        if intent.op == "LLM_CALL":
            return GovDecision.HITL, "t", "ask a human"
        return GovDecision.ALLOW, "t", "ok"


def test_a_model_call_held_for_a_human_and_a_steer_refused_meanwhile_are_in_the_spec(on) -> None:
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.schema.ingress import OperatorSteerReceived

    kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=_HoldsTheModelCall(), verify_machines=True))
    kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    kernel.transition(CtxAssemblyComplete())  # the model call is held
    kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="again"))  # refused, the hold stays
    assert shadow.CHECKED[0] == 3
    assert not shadow.SKIPPED


def test_another_pattern_is_not_judged_by_the_react_spec(on) -> None:
    kernel = RuntimeKernel(config=VERIFY)
    shadow.check(shadow.project(kernel.q), UserInputReceived(user_turn_id="t", text="x"), [], kernel.q, object())
    assert shadow.CHECKED[0] == 0
    assert shadow.SKIPPED.get("another pattern")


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
        queued_tools=list(queued),
        hitl_holds=holds or {},
        dp=NS(value="idle"),
        ctrl=NS(value="RUNNING"),
    )


def test_the_spec_does_not_look_where_the_kernel_has_several_calls_or_a_parked_result() -> None:
    from types import SimpleNamespace as NS

    assert shadow.project(_q(ops=("TOOL_CALL", "TOOL_CALL"))) is None
    assert shadow.project(_q(batch=True)) is None
    assert shadow.project(_q(holds={"h": NS(is_ingress=True, deferred=None)})) is None
    assert shadow.project(_q()) == ("idle", "none", "none", "running")


def test_a_lifecycle_step_must_say_exactly_what_the_spec_says() -> None:
    assert shadow._same_output("a", "a", True)
    assert not shadow._same_output("a", "b", True)
    assert shadow._same_output("none", "noop", False)


def test_steps_outside_the_table_are_counted_not_judged() -> None:
    class Unknown:
        pass

    class ReactPlugin:
        pass

    kernel = RuntimeKernel(config=VERIFY)
    idle = shadow.project(kernel.q)
    shadow.SKIPPED.clear()
    shadow.check(idle, Unknown(), [], kernel.q, ReactPlugin())  # an event the table has no input for
    shadow.check(
        None, UserInputReceived(user_turn_id="t", text="x"), [], kernel.q, ReactPlugin()
    )  # kernel left the table
    shadow.check(idle, Unknown(), [], kernel.q, object())  # another pattern
    assert set(shadow.SKIPPED) == {"no input for Unknown", "outside the table", "another pattern"}
    shadow.SKIPPED.clear()
