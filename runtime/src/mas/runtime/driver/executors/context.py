#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-CTX: the context of a turn. The assembler (``ctx``) holds the chat transcript the engine reads; the driver gives it
the kernel's request to assemble (answered ``CtxAssemblyComplete``), the ids of the run when a turn starts (``Bind``),
and a copy of the facts a step just logged (``Transcript``; the log keeps the session, the transcript is emptied each
turn).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.runtime.driver.executors import obs
from mas.runtime.driver.loop import Executor, Tap
from mas.runtime.driver.world import DriverTrace, World
from mas.runtime.kernel.run_event import max_event_seq, new_run_events
from mas.runtime.kernel.state import RunLedger
from mas.runtime.schema.ingress import CtxAssemblyComplete, UserInputReceived


class Context(Executor):
    name = "E-CTX"
    serves = ("RequestCtxAssembly",)
    answers = (CtxAssemblyComplete,)

    async def run(self, world: World, trace: DriverTrace, commands: list[Any]) -> list[Any]:
        ctx = world.ctx
        if ctx is None:
            return []
        if hasattr(ctx, "q_product"):
            ctx.q_product = world.kernel.q
        return [ctx.complete(command) for command in commands]


class Bind(Tap):
    """A user turn starts: its ids become the run's (world, assembler, operator) and it is the first hop of the log."""

    name = "E-CTX"

    def before(self, world: World, trace: DriverTrace, msg: Any) -> None:
        if not isinstance(msg, UserInputReceived):
            return
        world.task_id, world.upstream_cid, world.session_id = msg.task_id, msg.upstream_correlation_id, msg.session_id
        ctx = world.ctx
        if ctx is not None:
            ctx.handles.session_id, ctx.handles.agent_id = world.session_id, world.agent_id
        if world.observability is not None:
            world.observability.set_context(
                session_id=world.session_id, task_id=world.task_id, upstream_correlation_id=world.upstream_cid
            )
        if ctx is not None:
            obs.user_in(world, trace, msg.text)
            note = getattr(ctx, "note_user_input", None)
            if callable(note):
                note(msg.text, content=msg.content)


def _ledger(world: World) -> RunLedger | None:
    run = getattr(world.kernel, "run", None)
    return run if isinstance(run, RunLedger) else None


def _events(world: World) -> list[Any]:
    events = getattr(getattr(world.kernel, "run", None), "events", None)
    return list(events) if isinstance(events, (list, tuple)) else []


def project(world: World, rows: Sequence[Any] | None) -> None:
    """Copy the new rows of the log into the transcript (the host says so to the observers of the context)."""
    if world.ctx is not None:
        world.ctx.project(rows)


def after_step(world: World, msg: Any, seen_seq: int) -> None:
    """The facts a kernel step just logged go into the chat transcript; the coordinator is told the state moved."""
    run = _ledger(world)
    project(world, run.since(seen_seq) if run is not None else new_run_events(_events(world), seen_seq))
    if world.coordination is not None:
        world.coordination.on_internal_mutation(world.kernel.q, label=msg.kind.value)


class Transcript(Tap):
    name = "E-CTX"

    def before(self, world: World, trace: DriverTrace, msg: Any) -> None:
        run = _ledger(world)
        world.seen_seq = run.max_seq() if run is not None else max_event_seq(_events(world))

    def after(self, world: World, trace: DriverTrace, msg: Any, commands: Sequence[Any]) -> None:
        after_step(world, msg, world.seen_seq)
