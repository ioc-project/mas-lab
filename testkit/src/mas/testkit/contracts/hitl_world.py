#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A real kernel with one held tool call, for the checks on what the kernel does with a person's answer.

The model asks for one tool, the egress governance holds the call and asks a human; the answer is fed back through
the real driver. ``world(responder)`` answers in process with the responder; ``world(None)`` leaves the question open,
as when a person answers through the control surface.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.engine.simulated import SimulatedEngine
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.state_serialize import q_product_to_dict
from mas.runtime.registry import get_registry
from mas.runtime.schema.ingress import EngineIoReturn


class HoldEngine(SimulatedEngine):
    """The model asks for the tool ``t`` once and then answers; the tool returns a result; runs are counted."""

    def __init__(self) -> None:
        super().__init__()
        self.tool_runs = 0
        self.llm_calls = 0
        self.asked = False

    async def ainvoke(self, io: Any) -> Any:
        cid = io.correlation_id
        if io.op == "LLM_CALL":
            self.llm_calls += 1
            if not self.asked:
                self.asked = True
                return EngineIoReturn(
                    correlation_id=cid, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="t"
                )
            return EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text="answer")
        self.tool_runs += 1
        return EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="result")


class HoldTool:
    """Governance that asks a human before the tool runs."""

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        if intent.op == "TOOL_CALL":
            return GovDecision.HITL, "hold", "ask"
        return GovDecision.ALLOW, "hold", "ok"


def world(responder: Any | None = None) -> RuntimeInstance:
    cls = get_registry().resolve_by_type("design_pattern", "react").load_class()
    config = KernelConfig(
        pattern_plugin_id="react",
        agent_id="a",
        agent_spec={"communication": {"peers": ["b", "c"]}},
        egress_governance_plugin=HoldTool(),
        hitl_once_per_turn=True,
    )
    inst = RuntimeInstance.from_parts(engine=HoldEngine(), config=config, hitl=responder)
    inst.kernel.plugin = cls()
    return inst


def outcome(inst: RuntimeInstance, trace: Any) -> tuple:
    """What a turn came to: the text the user got and how many times the tool ran."""
    return tuple(getattr(c, "content", "") for c in trace.client_responses), inst.driver.engine.tool_runs


def state(inst: RuntimeInstance) -> dict:
    return q_product_to_dict(inst.kernel.q)
