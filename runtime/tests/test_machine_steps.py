#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The step observer: the scheduler specs say what step the kernel took (a record, never a judge)."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import steps
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived

EVENTS = KernelConfig(machine_events=True)


@pytest.fixture
def on():
    steps.CHECKED[0] = 0
    steps.JUDGED_BY.clear()
    yield


def test_the_runtime_engine_spec_sets_it() -> None:
    from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel, normalize_runtime_engine_spec

    spec = {"engine": {"machine_events": ["dp_scheduler", "activation"]}}
    cfg = apply_runtime_engine_to_kernel(KernelConfig(), normalize_runtime_engine_spec(spec))
    assert cfg.machine_events == ("dp_scheduler", "activation")


def test_verify_machines_is_the_old_name_of_machine_events() -> None:
    from mas.runtime.spec.runtime_engine import apply_runtime_engine_to_kernel, normalize_runtime_engine_spec

    cfg = apply_runtime_engine_to_kernel(
        KernelConfig(), normalize_runtime_engine_spec({"engine": {"verify_machines": True}})
    )
    assert cfg.machine_events is True


def test_a_kernel_without_machine_events_observes_nothing(on) -> None:
    kernel = RuntimeKernel(config=KernelConfig())
    kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    assert steps.CHECKED[0] == 0


def test_a_whole_react_turn_is_a_path_of_the_spec(on) -> None:
    kernel = RuntimeKernel(config=EVENTS)
    kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
    kernel.transition(CtxAssemblyComplete())
    cid = kernel.q.outbound_waits[0].correlation_id
    kernel.transition(EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="done"))
    assert steps.CHECKED[0] == 3 and steps.JUDGED_BY == {"dp_scheduler": 3}


def test_a_step_the_spec_does_not_allow_writes_nothing(on) -> None:
    from mas.runtime.schema.egress import RequestCtxAssembly
    from mas.runtime.schema.ingress import LifecyclePause

    kernel = RuntimeKernel(config=EVENTS)
    kernel.transition(LifecyclePause())
    steps.JUDGED_BY.clear()
    paused = steps.project(kernel.q)
    event = UserInputReceived(user_turn_id="t1", text="hi")
    # a paused kernel starts nothing: no input explains it, so no step is written (the judge says why, offline)
    assert steps.observe(paused, event, [RequestCtxAssembly()], kernel.q, kernel.plugin) is False
    assert steps.JUDGED_BY == {}


def test_a_step_of_another_pattern_is_explained_by_the_laws_every_pattern_keeps(on) -> None:
    from mas.runtime.kernel.state import DpState
    from mas.runtime.schema.egress import RequestCtxAssembly

    kernel = RuntimeKernel(config=EVENTS)
    before = steps.project(kernel.q)
    kernel.q.dp = DpState.CTX_BUILD
    event = UserInputReceived(user_turn_id="t", text="x")
    assert steps.observe(before, event, [RequestCtxAssembly()], kernel.q, object())  # a start is a start
    assert steps.JUDGED_BY == {"dp_laws": 1}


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

    assert steps._exact(_q(ops=("TOOL_CALL", "TOOL_CALL"))) is None
    assert steps._exact(_q(batch=True)) is None
    assert steps._exact(_q(holds={"h": NS(is_ingress=True, deferred=None)})) is None
    assert steps._exact(_q()) == ("IDLE", "none", "none", "running")


def test_a_lifecycle_step_must_say_exactly_what_the_spec_says() -> None:
    assert steps._same_output("a", "a", True)
    assert not steps._same_output("a", "b", True)
    assert steps._same_output("none", "noop", False)


def test_an_event_no_spec_has_a_move_for_writes_no_step(on) -> None:
    class Unknown:
        pass

    kernel = RuntimeKernel(config=EVENTS)
    idle = steps.project(kernel.q)
    assert steps.observe(idle, Unknown(), [], kernel.q, object()) is False
