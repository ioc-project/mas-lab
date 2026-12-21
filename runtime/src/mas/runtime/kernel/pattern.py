#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the kernel does for a design pattern that decides: it asks ``decide``, then carries the decision out.

The pattern answers with a value (``machines/design_pattern/decision.py``); here each kind of decision is one way to
go on: a model call, a tool call, a batch, a delegation, the answer. The pattern never touches the state, so the
steps below are the same for every pattern, and a step that fails leaves the data of the pattern as it was.

These three functions are the only way the kernel asks a pattern: :func:`handle` for an event of the ingress,
:func:`evaluate` for the next move once the ledger changed, :func:`steer` for an operator's steer.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.egress_gate import emit_scheduled_egress, schedule_tool_egress
from mas.runtime.kernel.ingress_step import apply_engine_io_return
from mas.runtime.kernel.parallel_tools import schedule_parallel_tools_egress
from mas.runtime.kernel.state import DpState, LifecycleState, QProduct, RunLedger
from mas.runtime.machines.design_pattern.decision import (
    Answer,
    CallMemory,
    CallModel,
    CallTool,
    CallTools,
    Decision,
    Quietly,
    Turn,
    Wait,
)
from mas.runtime.schema.egress import EgressSymbol, NoOp, RequestCtxAssembly
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    IngressSymbol,
    ToolCallSpec,
    UserInputReceived,
)


def turn_of(q: QProduct, run: RunLedger, config: KernelConfig, cause: str) -> Turn:
    """What the pattern is shown: the values of the state it reads (the ledger as a value of its own)."""
    return Turn(q.dp_data, RunLedger(run.state), config, q.running_spec, q.cot_pass, cause, q.dp == DpState.IDLE)


def handle(plugin: Any, q: QProduct, run: RunLedger, event: IngressSymbol, config: KernelConfig) -> list[EgressSymbol]:
    """One event of the ingress for a pattern."""
    if q.ctrl != LifecycleState.RUNNING:
        return []
    if isinstance(event, UserInputReceived) and q.dp == DpState.IDLE:
        q.dp_data = plugin.start(turn_of(q, run, config, "start"), event)
        q.dp = DpState.CTX_BUILD
        q.peer("ctx_collecting")
        return [RequestCtxAssembly(collect_id=event.user_turn_id)]
    if isinstance(event, CtxAssemblyComplete) and q.dp == DpState.CTX_BUILD:
        q.peer("ctx_assembled")
        q.dp = DpState.EVALUATING
        return _decide(plugin, q, run, config, "context")
    if q.dp == DpState.EGRESS_PENDING and q.scheduled_egress != "NONE":
        return emit_scheduled_egress(q, run, config)
    if isinstance(event, EngineIoReturn) and q.dp == DpState.AWAITING_INGRESS:

        def again(q: QProduct, run: RunLedger, *, config: KernelConfig) -> list[EgressSymbol]:
            return _decide(plugin, q, run, config, "return") if q.dp == DpState.EVALUATING else [NoOp()]

        return apply_engine_io_return(q, run, event, config=config, evaluate=again)
    return plugin.ignored()


def evaluate(plugin: Any, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
    """The pattern decides what follows the ledger as it is (the kernel is evaluating); nothing otherwise."""
    return _decide(plugin, q, run, config, "return") if q.dp == DpState.EVALUATING else []


def steer(plugin: Any, q: QProduct, event: object, config: KernelConfig) -> DpState:
    """An operator steer: the pattern says what its data becomes; the context is collected again."""
    q.dp_data = plugin.steer(turn_of(q, RunLedger(), config, "steer"), event)
    return DpState.CTX_BUILD


def _decide(plugin: Any, q: QProduct, run: RunLedger, config: KernelConfig, cause: str) -> list[EgressSymbol]:
    data, decision = plugin.decide(turn_of(q, run, config, cause))
    q.dp_data = data
    if isinstance(decision, Quietly):
        decision = decision.then
    elif cause == "return" and plugin.EVALUATED and not isinstance(decision, Wait):
        q.peer(plugin.EVALUATED)  # what is done is at rest, the context cycle is over
    out = execute(decision, q, run, config)
    if isinstance(decision, CallTools):  # the pattern learns the ids the kernel gave the calls it asked for
        q.dp_data = plugin.sent(q.dp_data, tuple(q.calls.by_cid) if len(decision.specs or ()) > 1 else (None,))
    return out


def execute(decision: Decision, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
    """Carry out one decision: the same steps whichever pattern decided."""
    if isinstance(decision, Answer):
        q.dp = DpState.IDLE
        q.scheduled_egress = "NONE"
        return [decision.response]
    if isinstance(decision, Wait):
        return [NoOp()]
    config = _bound(config, decision.binding)
    if isinstance(decision, CallModel):
        if decision.cot_pass is not None:
            q.apply("facts", "set", field="cot_pass", value=decision.cot_pass)
        return _call(q, run, config, "LLM_CALL")
    if isinstance(decision, CallTool):
        if decision.name is not None:
            q.apply("calls", "pending_tool", name=decision.name, args=dict(decision.arguments or {}))
        return schedule_tool_egress(q, run, config)
    if isinstance(decision, CallTools):
        specs = list(decision.specs) if decision.specs is not None else _reply_batch(q)
        return schedule_parallel_tools_egress(q, run, config, specs)
    if isinstance(decision, CallMemory):
        return _call(q, run, config, "MEMORY_OP")
    return _call(q, run, config, "TRANSPORT_MSG")


def _call(q: QProduct, run: RunLedger, config: KernelConfig, op: str) -> list[EgressSymbol]:
    q.scheduled_egress = op  # type: ignore[assignment]
    q.dp = DpState.EGRESS_PENDING
    return emit_scheduled_egress(q, run, config)


def _bound(config: KernelConfig, binding: Any) -> KernelConfig:
    if binding is None:
        return config
    spec = dict(getattr(config, "agent_spec", None) or {})
    spec["design_pattern"] = dict(binding)
    return dataclasses.replace(config, agent_spec=spec)


def _reply_batch(q: QProduct) -> list[ToolCallSpec]:
    """The calls of the model's reply (the kernel kept them when it took the reply), which it forgets now."""
    specs = [
        ToolCallSpec(
            tool_name=str(row.get("tool_name") or "tool"), tool_arguments=dict(row.get("tool_arguments") or {})
        )
        for row in q.parallel_tool_batch
    ]
    q.assign("parallel_tool_batch", [])
    return specs
