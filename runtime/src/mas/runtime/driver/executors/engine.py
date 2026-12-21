#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The engine side of the seam: read what the engine is, run one call of it, fold a steer into its answers.

An ``InvokeEngineIo`` is answered by an ``EngineIoReturn``; an exception of the call becomes an ERROR return (so that
the call's envelope closes). A steer cancels the model call, never a tool.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mas.runtime.contracts.engine import CallDescription, ainvoke_call, capabilities_of
from mas.runtime.driver.obs_tap import ExchangeSnapshot, tool_def_names
from mas.runtime.edge.envelope import LlmCallRequest
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn, IngressSymbol, OperatorSteerReceived, UserInputReceived


def _described(engine: Any) -> CallDescription:
    """What an ``llm`` engine says of its next model call; an engine that does not declare ``llm`` says nothing."""
    if "llm" not in capabilities_of(engine):
        return CallDescription()
    return engine.describe()


def engine_model_id(engine: Any) -> str:
    """Model id the engine will actually call."""
    return _described(engine).model


def engine_manifest(engine: Any) -> dict[str, Any] | None:
    """Agent manifest the engine runs."""
    return _described(engine).manifest


def llm_request_for(engine: Any, record: Any, op: str) -> LlmCallRequest | None:
    """The request ``engine`` is about to send for ``op``; ``None`` for non-LLM ops. ``max_tokens`` is the cap actually
    sent (``OutputLimits.budget``, where ``max_completion_tokens`` wins); ``temperature`` is the configured one."""
    if op != "LLM_CALL":
        return None
    call = _described(engine)
    return LlmCallRequest(
        model=record.model or call.model,
        messages=list(record.messages) if record.messages else None,
        offered_tools=tool_def_names(record.tools) or None,
        max_tokens=call.max_tokens,
        temperature=float(call.temperature) if call.temperature is not None else None,
        reasoning_effort=call.reasoning_effort,
    )


def payload_json(obj: object) -> str:
    if hasattr(obj, "model_dump"):
        data = obj.model_dump(mode="json", exclude={"provider_state"})  # type: ignore[union-attr]
    elif isinstance(obj, dict):
        data = obj
    else:
        return str(obj)
    return json.dumps(data, ensure_ascii=False, indent=2)


async def snapshot(engine: Any, op: str, *, correlation_id: int = 0) -> ExchangeSnapshot | None:
    if not capabilities_of(engine) & {"llm", "tools"}:
        return None
    snap = await engine.aexchange_snapshot(op, correlation_id=correlation_id)
    return snap if isinstance(snap, ExchangeSnapshot) else None


def _stop(io: InvokeEngineIo, response_kind: str, text: str, finish_reason: str) -> EngineIoReturn:
    return EngineIoReturn(
        correlation_id=io.correlation_id,
        response_kind=response_kind,
        next_step="STOP",
        text=text,
        finish_reason=finish_reason,
    )


async def invoke(engine: Any, session_id: str, io: InvokeEngineIo) -> EngineIoReturn:
    """Run one engine op; an exception becomes an ERROR return. A hard interrupt cancels the model task only (tools are
    not rolled back), an outer cancellation still propagates. Only a model call is registered as interruptible: a tool
    of a parallel batch must not replace the model's task nor clear its entry."""
    from mas.runtime.driver import inflight as inflight

    inner = asyncio.create_task(ainvoke_call(engine, io))
    is_llm = io.op == "LLM_CALL"
    if is_llm:
        inflight.register(session_id, inner)
    try:
        return await inner
    except asyncio.CancelledError:
        if inner.cancelled():
            if inflight.peek_preempt(session_id) is not None:
                return _stop(io, "MODEL_TEXT", inflight.take_partial(session_id), "preempted")
            if inflight.peek_replace(session_id) is not None:
                inflight.take_partial(session_id)
                return _stop(io, "MODEL_TEXT", "", "replaced")
            return _stop(io, "ERROR", "cancelled", "cancelled")
        inner.cancel()
        try:
            await inner
        except (asyncio.CancelledError, Exception):
            pass
        raise
    except Exception as exc:
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="ERROR", next_step="STOP", text=str(exc))
    finally:
        if is_llm:
            inflight.clear(session_id)


def with_pending_steer(session_id: str, returns: list[IngressSymbol]) -> list[IngressSymbol]:
    """A steer or a replacement that arrived while the model ran follows the return it cut short."""
    from mas.runtime.driver.inflight import pop_preempt, pop_replace

    def cut(reason: str) -> EngineIoReturn | None:
        return next((r for r in returns if isinstance(r, EngineIoReturn) and r.finish_reason == reason), None)

    pending = pop_preempt(session_id)
    if pending is not None:
        steered = cut("preempted")
        if steered is None:
            return returns
        steer = OperatorSteerReceived(
            steer_id=f"steer{steered.correlation_id}",
            context_text=pending.text,
            source=pending.source,
            sender=pending.sender,
            intent=pending.intent,
        )
        return [*returns, steer]
    replacement = pop_replace(session_id)
    replaced = cut("replaced") if replacement is not None else None
    if replacement is None or replaced is None:
        return returns
    user = UserInputReceived(
        user_turn_id=f"replace{replaced.correlation_id}",
        text=replacement.text,
        session_id=session_id,
        source=replacement.source,
        sender=replacement.sender,
        intent=replacement.intent,
    )
    return [*returns, user]
