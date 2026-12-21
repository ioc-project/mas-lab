#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-MODEL, E-TOOL, E-MEM, E-NET: the calls the kernel lets out, run by the engine, answered as returns.

One class serves the four ops of ``InvokeEngineIo``, each under its own name. The calls of a step are taken together:
each is announced (exchange record, envelope, call id), they run side by side in chunks of the engine's queue depth,
each return is recorded. A call whose wait the kernel dropped meanwhile (a pause, an abort) is not sent: it was
answered as interrupted.
"""

from __future__ import annotations

import asyncio
from typing import Any

from mas.runtime.contracts.delegation import parse_delegate_tool_name
from mas.runtime.contracts.tool_semantics import bound_tool_semantics
from mas.runtime.driver.executors import clock, engine, obs
from mas.runtime.driver.loop import Executor
from mas.runtime.driver.world import DriverTrace, ExchangeRecord, World
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn, IngressSymbol, OperatorSteerReceived, UserInputReceived


def _tool_spec(q: Any, cid: int) -> tuple[str, dict]:
    by_cid = q.pending_tools_by_cid.get(cid)
    if by_cid is not None:
        return str(by_cid[0] or ""), dict(by_cid[1] or {})
    return str(q.pending_tool_name or ""), dict(q.pending_tool_args or {})


async def request_record(world: World, sym: InvokeEngineIo, raw: str) -> tuple[ExchangeRecord, str]:
    """The record of the call that is about to leave, and the name of the tool to track for its return."""
    q, eng = world.kernel.q, world.engine
    model = engine.engine_model_id(eng) or None
    if sym.op != "TOOL_CALL":
        snap = await engine.snapshot(eng, sym.op, correlation_id=sym.correlation_id) if eng is not None else None
        return (
            obs.hop(
                world,
                "llm_request",
                text=snap.note if snap is not None else "",
                correlation_id=sym.correlation_id,
                op=sym.op,
                messages=snap.messages if snap is not None else None,
                tools=snap.tools if snap is not None else None,
                model=model,
                engine_raw=raw,
            ),
            "",
        )
    name, args = "", None
    by_cid = q.pending_tools_by_cid.get(sym.correlation_id)
    if by_cid is not None:
        name, args = by_cid[0], dict(by_cid[1] or {})
    elif q.pending_tool_name:
        name, args = q.pending_tool_name, dict(q.pending_tool_args or {})
    record = obs.hop(
        world,
        "tool_call",
        correlation_id=sym.correlation_id,
        op=sym.op,
        tool_name=name or None,
        tool_arguments=args,
        semantics=bound_tool_semantics(eng, name or None, args, ctx=world.ctx),
        destructive=sym.destructive,
        model=model,
        engine_raw=raw,
    )
    return record, name


def record_return(world: World, trace: DriverTrace, io: InvokeEngineIo, ret: IngressSymbol) -> None:
    """The exchange record of a return. Not the transcript: the return is not an accepted fact yet (a SKIP or a BLOCK
    must not leak into the next prompt), and its end event is the envelope's."""
    if not isinstance(ret, EngineIoReturn):
        return
    name: str | None = None
    args: dict[str, Any] | None = None
    semantics: dict[str, Any] | None = None
    if io.op == "TOOL_CALL":
        name = world.tool_by_cid.pop(ret.correlation_id, None)
        semantics = world.semantics_by_cid.pop(ret.correlation_id, None)
    elif io.op == "LLM_CALL" and ret.next_step == "TOOL_CALL" and ret.tool_name:
        name, args = ret.tool_name, dict(ret.tool_arguments or {})
        semantics = bound_tool_semantics(world.engine, name, args, ctx=world.ctx)
    common = dict(
        correlation_id=ret.correlation_id,
        op=io.op,
        response_kind=ret.response_kind,
        tool_name=name,
        semantics=semantics,
        model=engine.engine_model_id(world.engine) or None,
        engine_raw=engine.payload_json(ret) if world.capture_engine_io else "",
    )
    if io.op == "LLM_CALL":
        record = obs.hop(
            world,
            "llm_response",
            text=ret.text or "",
            next_step=ret.next_step,
            tool_arguments=args,
            cache_status=ret.cache_status,
            cache_layer=ret.cache_layer or "",
            usage=dict(ret.usage) if ret.usage else None,
            **common,
        )
    elif io.op == "TOOL_CALL" and ret.text:
        record = obs.hop(world, "tool_result", text=ret.text, **common)
    else:
        return
    obs.emit(world, trace, record)


def _bound_observability(world: World) -> Any:
    from mas.runtime.kernel.runtime_context import get_governance_observability

    return get_governance_observability() or world.observability


def _parallel_group(world: World, ios: list[InvokeEngineIo], boundary: str, group_id: str) -> None:
    operator = _bound_observability(world)
    record = getattr(operator, "record_parallel_group", None)
    if not callable(record):
        return
    q, call_id_for = world.kernel.q, getattr(operator, "call_id_for", None)
    tools = [
        {
            "correlation_id": sym.correlation_id,
            "call_id": str(call_id_for(sym.correlation_id, "TOOL_CALL") or "") if callable(call_id_for) else "",
            "tool_name": by_cid[0],
            "arguments": dict(by_cid[1]),
        }
        for sym in ios
        if (by_cid := q.pending_tools_by_cid.get(sym.correlation_id)) is not None
    ]
    if tools:
        record(boundary=boundary, group_id=group_id, tools=tools, correlation_id=ios[0].correlation_id)


def _wait_state(world: World, sym: InvokeEngineIo, boundary: str) -> None:
    """WAIT / RESUME markers around a delegation tool call (the native transform turns each into a tiny span)."""
    if sym.op != "TOOL_CALL":
        return
    tool_name, _args = _tool_spec(world.kernel.q, sym.correlation_id)
    if parse_delegate_tool_name(tool_name) is None:
        return
    from mas.runtime.schema.observability import ObsPhase

    record = getattr(_bound_observability(world), "record_envelope_activity", None)
    if not callable(record):
        return
    role = "WAIT" if boundary == "start" else "RESUME"
    record(
        symbol=f"WAIT_STATE_{role}",
        activity="wait_state",
        boundary=boundary,
        phase=ObsPhase.EXECUTE,
        correlation_id=sym.correlation_id,
        machine_id="M_coord",
        payload={
            "op": "TOOL_CALL",
            "tool_name": tool_name,
            "wait_link_id": f"delegate-{sym.correlation_id}",
            "wait_role": role,
            "wait_scope": "delegation",
            "wait_note": (
                "agent wait on tool call; tool wait on delegated reply"
                if role == "WAIT"
                else "delegated reply received; resume caller"
            ),
        },
    )


async def _announce(world: World, trace: DriverTrace, orig: InvokeEngineIo) -> InvokeEngineIo:
    """The bookkeeping of one call before it leaves; the call, with its own call id and parent call id."""
    from mas.runtime.edge.envelope import EnvelopeContext, contract_kind_for_op, run_contract_execute_obs

    q, eng = world.kernel.q, world.engine
    raw = engine.payload_json(orig) if world.capture_engine_io else ""
    record, tracked = await request_record(world, orig, raw)
    obs.emit(world, trace, record)
    if tracked:
        world.tool_by_cid[orig.correlation_id] = tracked
        if record.semantics:
            world.semantics_by_cid[orig.correlation_id] = record.semantics
    if orig.op == "TOOL_CALL":
        by_cid = q.pending_tools_by_cid.get(orig.correlation_id)
        if by_cid is not None:
            setter = getattr(eng, "set_tool_for_correlation", None)
            if callable(setter):
                setter(orig.correlation_id, by_cid[0], by_cid[1])
            elif callable(setter := getattr(eng, "set_scheduled_tool", None)):
                setter(by_cid[0], by_cid[1])
        elif q.pending_tool_name and callable(setter := getattr(eng, "set_scheduled_tool", None)):
            setter(q.pending_tool_name, dict(q.pending_tool_args))
    by_cid = q.pending_tools_by_cid.get(orig.correlation_id)
    env = EnvelopeContext(
        q=q,
        correlation_id=orig.correlation_id,
        contract=contract_kind_for_op(orig.op),
        scheduled_op=orig.op,
        observability=_bound_observability(world),
        tool_name=by_cid[0] if by_cid is not None else q.pending_tool_name,
        tool_arguments=dict((by_cid[1] if by_cid is not None else q.pending_tool_args) or {}),
        destructive=orig.destructive,
        llm_request=engine.llm_request_for(eng, record, orig.op),
    )
    run_contract_execute_obs(env)
    _wait_state(world, orig, "start")
    if env.observability is not None and (own := env.observability.call_id_for(orig.correlation_id, orig.op)):
        updates: dict = {"call_id": own}
        if parent := env.observability.parent_call_id_for(own):
            updates["parent_call_id"] = parent
        orig = orig.model_copy(update=updates)
    return orig


class Calls(Executor):
    """Answers the returns, and the steer or replacement that cut a model call short."""

    answers = (EngineIoReturn, OperatorSteerReceived, UserInputReceived)
    deferred = True

    async def run(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        q, eng = world.kernel.q, world.engine
        if eng is None:
            return []
        group = None
        if len(commands) > 1 and all(sym.op == "TOOL_CALL" for sym in commands):
            group = clock.fresh_id()
            _parallel_group(world, commands, "start", group)
        prepared = [await _announce(world, trace, orig) for orig in commands]
        depth = max(1, world.kernel.config.engine_queue_depth)
        sent: list[InvokeEngineIo] = []
        results: list[EngineIoReturn] = []
        for start in range(0, len(prepared), depth):
            chunk = [sym for sym in prepared[start : start + depth] if q.calls.is_waiting(sym.correlation_id)]
            sent.extend(chunk)
            results.extend(await asyncio.gather(*(engine.invoke(eng, world.session_id, sym) for sym in chunk)))
        for sym, ret in zip(sent, results, strict=True):
            record_return(world, trace, sym, ret)
            _wait_state(world, sym, "end")
        if group is not None:
            _parallel_group(world, commands, "end", group)
        return engine.with_pending_steer(world.session_id, list(results))


class Model(Calls):
    name = "E-MODEL"
    serves = ("InvokeEngineIo.LLM_CALL",)


class Tool(Calls):
    name = "E-TOOL"
    serves = ("InvokeEngineIo.TOOL_CALL",)


class Memory(Calls):
    name = "E-MEM"
    serves = ("InvokeEngineIo.MEMORY_OP",)


class Net(Calls):
    name = "E-NET"
    serves = ("InvokeEngineIo.TRANSPORT_MSG",)
