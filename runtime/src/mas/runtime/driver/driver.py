#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Runtime driver: feeds the kernel and serves its commands to the executors until the run is quiet.

``KernelDriver`` is the world of one agent run (``world.py``) with the entry points callers use (``feed``, ``afeed``,
``run``, ``arun``). The loop is ``loop.py``, the effects are the executors of ``executors/``; what stays here is the
kernel as a machine of that loop.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.aio import configure_sync_threads
from mas.runtime.contracts.observability import ExchangePlugin
from mas.runtime.contracts.session_handles import current_spec_for_advertise
from mas.runtime.driver.executors import TABLE, TAPS, obs
from mas.runtime.driver.executors.engine import engine_manifest, engine_model_id, llm_request_for
from mas.runtime.driver.loop import drive
from mas.runtime.driver.sync_bridge import SyncBridge
from mas.runtime.driver.world import DriverStep, DriverTrace, ExchangeKind, ExchangeRecord, World
from mas.runtime.edge.ingress_validate import validate_ingress
from mas.runtime.kernel.runtime_context import runtime_binding
from mas.runtime.layers.lifecycle import Lifecycle, call_stop
from mas.runtime.machines.gov import gov_is_hitl_pending
from mas.runtime.schema.egress import RaiseBoundaryError
from mas.runtime.schema.ingress import IngressSymbol

__all__ = [
    "DriverStep",
    "DriverTrace",
    "ExchangeKind",
    "ExchangeRecord",
    "KernelDriver",
    "KernelMachine",
    "engine_manifest",
    "engine_model_id",
    "llm_request_for",
]


def inbound_scope(event: Any):
    """The sender and intent of a message are bound while the kernel takes it (a delegated turn knows who asked)."""
    sender, intent = str(getattr(event, "sender", "") or ""), str(getattr(event, "intent", "") or "")
    if not sender and not intent:
        return nullcontext()
    from mas.runtime.contracts.agent_comm import bound_inbound

    return bound_inbound(sender=sender, intent=intent)


class KernelMachine:
    """The kernel as the machine of the loop: it admits an ingress symbol the ledger can place, steps on it, gives up a
    turn."""

    def admit(self, world: World, msg: IngressSymbol) -> bool:
        kernel = world.kernel
        kernel.set_running_spec(current_spec_for_advertise(world.ctx) or None if world.ctx is not None else None)
        return validate_ingress(
            msg,
            last_correlation_id=kernel.run.state.rows[-1].correlation_id if kernel.run.state.rows else 0,
            pending_correlation_id=kernel.q.calls.pending_cid,
            inflight_correlation_ids=kernel.q.calls.ids(),
        )

    def step(self, world: World, trace: DriverTrace, msg: IngressSymbol):
        with inbound_scope(msg):
            return world.kernel.transition(msg).egress

    def abandon(self, world: World, trace: DriverTrace, left: int) -> None:
        obs.abandon_in_flight(world, "step budget exhausted")
        world.kernel.abandon_turn()  # else the kernel waits for calls nobody answers and ignores the next input
        trace.boundary_errors.append(
            RaiseBoundaryError(
                code="STEP_BUDGET_EXHAUSTED",
                recoverable=False,
                message=(
                    f"max_auto_steps ({world.max_auto_steps}) exhausted with {left} item(s) still queued "
                    "and undispatched "
                ),
            )
        )

    def finish(self, world: World, trace: DriverTrace) -> None:
        trace.awaiting_hitl = gov_is_hitl_pending(world.kernel.q)
        if world.observability is not None:
            trace.observability_events = list(world.observability.events)


MACHINE = KernelMachine()


@dataclass
class KernelDriver(World, Lifecycle):
    """Feed ingress, serve the egress to the mock HITL, engine and context until quiescent."""

    _bridge: SyncBridge = field(default_factory=SyncBridge, repr=False)

    def __post_init__(self) -> None:
        threads = getattr(self.kernel.config, "sync_threads", None)
        if isinstance(threads, int) and not isinstance(threads, bool) and threads >= 1:
            configure_sync_threads(threads)
        if self.ctx is not None:
            if self.observability is not None:
                self.ctx.observability = self.observability
            if self.engine is not None:
                self.ctx.engine = self.engine
                bound_manifest = engine_manifest(self.engine)
                if bound_manifest is not None:
                    self.ctx.manifest = bound_manifest

    def stop(self) -> None:
        call_stop(self.engine)
        self._bridge.close()

    def feed(self, event: IngressSymbol) -> DriverTrace:
        """Sync entry for callers that are not async: :meth:`afeed` on this driver's own loop."""
        return self._bridge.run(self.afeed(event))

    async def afeed(self, event: IngressSymbol) -> DriverTrace:
        with runtime_binding(self.coordination, self.observability), inbound_scope(event):
            try:
                return await drive(self, MACHINE, TAPS, TABLE, event)
            except BaseException as exc:
                obs.abandon_in_flight(self, f"aborted: {type(exc).__name__}")
                raise

    async def arun(self, events: list[IngressSymbol]) -> DriverTrace:
        merged = DriverTrace()
        for event in events:
            part = await self.afeed(event)
            merged.steps.extend(part.steps)
            merged.client_responses.extend(part.client_responses)
            merged.hitl_requests.extend(part.hitl_requests)
            merged.boundary_errors.extend(part.boundary_errors)
            merged.rejected_ingress.extend(part.rejected_ingress)
            merged.exchanges.extend(part.exchanges)
            merged.awaiting_hitl = part.awaiting_hitl
        return merged

    def run(self, events: list[IngressSymbol]) -> DriverTrace:
        """Sync entry for callers that are not async: :meth:`arun` on this driver's own loop."""
        return self._bridge.run(self.arun(events))

    def subscribe_exchange(self, plugin: ExchangePlugin) -> None:
        """Register a read-only ExchangePlugin (additive; never overwrites others)."""
        if plugin not in self.exchange_plugins:
            self.exchange_plugins.append(plugin)
