#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A turn the driver gives up on (the dispatch ceiling ran out) ends in the kernel, so the next input starts a turn."""

from __future__ import annotations

from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.engine.simulated import SimulatedEngine
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import DpState
from mas.runtime.schema.ingress import EngineIoReturn


class _AlwaysTool(SimulatedEngine):
    async def ainvoke(self, io):
        if io.op == "LLM_CALL":
            return EngineIoReturn(
                correlation_id=io.correlation_id, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="t"
            )
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="r"
        )


def test_the_next_input_starts_a_turn_after_the_ceiling_was_hit() -> None:
    # Kills: leaving the kernel in AWAITING_INGRESS on STEP_BUDGET_EXHAUSTED (every later input was ignored).
    inst = RuntimeInstance.from_parts(
        engine=_AlwaysTool(), config=KernelConfig(pattern_plugin_id="react", max_auto_steps=20)
    )
    first = inst.run_user_text("one")
    assert [e.code for e in first.boundary_errors] == ["STEP_BUDGET_EXHAUSTED"]
    q = inst.kernel.q
    assert q.dp == DpState.IDLE and q.outbound_waits == ()
    second = inst.run_user_text("two", turn_id="u2")
    assert second.boundary_errors, "the second turn was ignored"
    assert second.boundary_errors[0].code == "STEP_BUDGET_EXHAUSTED"  # the second turn ran, and hit the ceiling too
    assert [e.text for e in second.exchanges if e.kind == "user_in"] == ["two"]  # the user text reached the turn


def test_a_ceiling_hit_with_a_held_human_answer_keeps_that_answer() -> None:
    # Kills: abandoning the turn also dropping a hold the human still owes an answer to (keep_holds).
    from test_kernel_fidelity import HoldEveryTool

    inst = RuntimeInstance.from_parts(
        engine=_AlwaysTool(),
        config=KernelConfig(pattern_plugin_id="react", max_auto_steps=20, egress_governance_plugin=HoldEveryTool()),
    )
    inst.run_user_text("one")
    q = inst.kernel.q
    assert q.hitl_holds
    held = dict(q.hitl_holds)
    inst.kernel.abandon_turn()  # what the driver does when its dispatch ceiling runs out
    assert dict(q.hitl_holds) == held and q.outbound_waits  # the question is still open
    assert not any(r.response_kind == "ERROR" for r in inst.kernel.run.events)  # a held call is not answered yet
