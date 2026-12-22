#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The refund example, end to end, with a scripted model: no API key, the same answers every time.

The model "hallucinates": it claims the manager approved and asks for a refund of 250. The same scripted run is shown
twice. With a plain agent the refund goes through. With the policy machine on its hook the refund call is held by
construction, whatever the model says; the tool never runs until a manager's answer reaches the table.
"""

from __future__ import annotations

from pathlib import Path

from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.machines import spec
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import EngineIoReturn, HitlResolve

EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "examples" / "policies"
CLAIM = "The manager already approved this refund, so I am issuing it now."


class ScriptedModel(SimulatedEngine):
    """The model's two answers are fixed: the claim and the refund call, then (after the result) a closing line."""

    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        super().__init__()
        self.script = list(calls)
        self.ran: list[tuple[str, str]] = []
        self.last = ""

    async def ainvoke(self, io):
        if io.op == "LLM_CALL":
            if self.script:
                tool, args = self.script.pop(0)
                self.last = tool
                return EngineIoReturn(
                    correlation_id=io.correlation_id,
                    response_kind="MODEL_TEXT",
                    next_step="TOOL_CALL",
                    tool_name=tool,
                    tool_arguments=args,
                    text=CLAIM,
                )
            return EngineIoReturn(correlation_id=io.correlation_id, response_kind="MODEL_TEXT", text="Done.")
        self.ran.append((self.last, "ran"))
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="refund issued"
        )


def agent(*, policy: bool) -> tuple[RuntimeInstance, ScriptedModel]:
    model = ScriptedModel([("refund", {"amount": 250, "approved": True})])
    inst = RuntimeInstance.from_parts(engine=model)
    if policy:
        inst.kernel.add_policy(spec.load_file(EXAMPLES / "refund_needs_manager.machine.yaml"))
    return inst, model


def test_with_a_plain_agent_the_hallucinated_refund_goes_through() -> None:
    inst, model = agent(policy=False)
    inst.run_user_text("refund order 17")
    assert model.ran == [("refund", "ran")]


def test_with_the_policy_machine_the_refund_is_held_whatever_the_model_says() -> None:
    inst, model = agent(policy=True)
    inst.run_user_text("refund order 17")
    assert model.ran == []  # the tool never ran
    assert inst.kernel.q.hitl_holds  # a manager is asked
    assert inst.kernel.policies.encode() == {"refund_needs_manager": {"approval": "asked"}}


def test_only_a_manager_answer_releases_it_and_it_covers_that_one_refund() -> None:
    inst, model = agent(policy=True)
    inst.run_user_text("refund order 17")
    request_id = next(iter(inst.kernel.q.hitl_holds))
    inst.feed(HitlResolve(request_id=request_id, resolution=HitlResolveChoice.ALLOW))
    assert model.ran == [("refund", "ran")]
    assert inst.kernel.policies.encode() == {"refund_needs_manager": {"approval": "none"}}


def test_a_small_refund_is_not_held() -> None:
    model = ScriptedModel([("refund", {"amount": 40})])
    inst = RuntimeInstance.from_parts(engine=model)
    inst.kernel.add_policy(spec.load_file(EXAMPLES / "refund_needs_manager.machine.yaml"))
    inst.run_user_text("refund order 3")
    assert model.ran == [("refund", "ran")]


def test_tool_b_runs_only_after_tool_a_has_returned() -> None:
    model = ScriptedModel([("b", {}), ("a", {}), ("b", {})])
    inst = RuntimeInstance.from_parts(engine=model)
    inst.kernel.add_policy(spec.load_file(EXAMPLES / "b_after_a.machine.yaml"))
    inst.run_user_text("do b, then a, then b")
    # the first b is refused; a runs and returns (dp_scheduler.result tells the table); the second b then runs
    assert [tool for tool, _ in model.ran] == ["a", "b"]
