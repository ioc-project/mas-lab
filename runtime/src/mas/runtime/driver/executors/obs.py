#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-OBS: what the driver tells the observers of a run (operator, coordinator, exchange log). Fire and forget: nothing
an observer says changes what the kernel does. The plugins of the exchange log are read-only subscribers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.runtime.driver.executors import clock
from mas.runtime.driver.loop import Tap
from mas.runtime.driver.world import DriverTrace, ExchangeRecord, World
from mas.runtime.schema.egress import EgressKind, EmitClientResponse, InvokeEngineIo, RaiseBoundaryError
from mas.runtime.schema.observability import ObsEventKind


def emit(world: World, trace: DriverTrace, record: ExchangeRecord) -> None:
    trace.exchanges.append(record)
    for plugin in world.exchange_plugins:
        plugin.on_exchange(record)


def hop(world: World, kind: str, **fields: Any) -> ExchangeRecord:
    """A record of this agent now (the clock is E-CLOCK's)."""
    ts_mono, ts_wall = clock.stamp()
    return ExchangeRecord(kind=kind, ts_mono=ts_mono, ts_wall=ts_wall, agent_id=world.agent_id, **fields)  # type: ignore[arg-type]


def _caller(world: World) -> str | None:
    """The agent that asked this one, when this turn is a delegated one (a peer, not the user, is the other end)."""
    caller = str(world.caller_agent_id or "").strip()
    return caller if caller and caller != str(world.agent_id or "").strip() else None


def user_in(world: World, trace: DriverTrace, text: str) -> None:
    emit(world, trace, hop(world, "user_in", text=text, caller_agent_id=_caller(world)))


def user_out(world: World, trace: DriverTrace, sym: EmitClientResponse) -> None:
    emit(
        world,
        trace,
        hop(world, "user_out", text=sym.content, finish_reason=sym.finish_reason, caller_agent_id=_caller(world)),
    )


def _gov_block(world: World, policy_name: str, text: str) -> ExchangeRecord:
    return hop(world, "gov_block", text=text, policy_name=policy_name or None)


def gov_block_of(world: World, trace: DriverTrace, sym: RaiseBoundaryError) -> None:
    """The governance block a boundary error reports, once per policy."""
    if sym.code not in {"GOV_BLOCK", "GOV_TERMINATE"}:
        return
    if any(ex.kind == "gov_block" and ex.policy_name == (sym.policy_name or None) for ex in trace.exchanges):
        return
    emit(world, trace, _gov_block(world, sym.policy_name, sym.message or sym.code))


def gov_blocks(world: World, trace: DriverTrace) -> None:
    """AGENT->GOV on ``--trace`` when egress governance BLOCKs, the recovery of a tool call that never raises
    included."""
    if world.observability is None:
        return
    new = []
    for ev in reversed(world.observability.events):  # the log only grows, in order of seq: read its tail
        if ev.seq <= world.gov_seq:
            break
        new.append(ev)
    for ev in reversed(new):
        world.gov_seq = ev.seq
        if ev.kind != ObsEventKind.GOVERNANCE_DECISION:
            continue
        payload = ev.payload or {}
        if payload.get("hook") != "egress" or payload.get("checkpoint") != "after":
            continue
        if payload.get("decision") not in {"BLOCK", "TERMINATE"}:
            continue
        policy_name = ev.policy_name or str(payload.get("policy_name") or "")
        text = str(payload.get("reason") or payload.get("decision") or "")
        if any(
            ex.kind == "gov_block" and (ex.policy_name or "") == policy_name and ex.text == text
            for ex in trace.exchanges
        ):
            continue
        emit(world, trace, _gov_block(world, policy_name, text))


def abandon_in_flight(world: World, reason: str) -> None:
    """Close the observability interval of every engine call the run abandons (on the bound operator, and on ours)."""
    from mas.runtime.kernel.runtime_context import get_governance_observability

    operators = {id(o): o for o in (get_governance_observability(), world.observability) if o is not None}
    for operator in operators.values():
        operator.abandon_open_engine_calls(reason)


class Obs(Tap):
    """After a step: the operator records the message and each command, the coordinator is told a call left or a
    human was asked, and the governance blocks the step caused become exchanges."""

    name = "E-OBS"

    def after(self, world: World, trace: DriverTrace, msg: Any, commands: Sequence[Any]) -> None:
        op, q = world.observability, world.kernel.q
        if op is not None:
            op.record_ingress(msg, q)
            for sym in commands:
                if world.coordination is not None:
                    if sym.kind == EgressKind.INVOKE_ENGINE_IO and isinstance(sym, InvokeEngineIo):
                        world.coordination.after_egress_allowed(q)
                    elif sym.kind == EgressKind.EMIT_HITL_REQUEST:
                        world.coordination.on_egress_hitl(q)
                if sym.kind != EgressKind.INVOKE_ENGINE_IO:
                    op.record_egress(sym, q)
        gov_blocks(world, trace)
