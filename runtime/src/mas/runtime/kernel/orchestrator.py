#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure Mealy kernel orchestrator — transition(Σ_in) → list[Σ_out]."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.boundary.pattern_gate import PatternGate
from mas.runtime.kernel import shadow
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.dp_step import step_design_pattern
from mas.runtime.kernel.hitl_step import apply_hitl_resolve, log_unanswerable_hitl
from mas.runtime.kernel.ingress_step import stop_if_passed
from mas.runtime.kernel.state import (
    DpState,
    LifecycleState,
    QProduct,
    RunLedger,
    copy_state,
    end_turn,
    reset_turn_scope,
    restore_state,
)
from mas.runtime.kernel.steer_step import step_steer
from mas.runtime.machines import trace as machine_trace
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.machines.gov import gov_first_hold_id, gov_is_hitl_pending
from mas.runtime.machines.policy import PolicySet
from mas.runtime.registry import get_registry
from mas.runtime.schema.egress import EgressSymbol, RaiseBoundaryError
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import (
    HitlApprove,
    HitlResolve,
    IngressSymbol,
    LifecycleAbort,
    LifecyclePause,
    LifecycleResume,
    OperatorSteerReceived,
    UserInputReceived,
)
from mas.runtime.state.accounting import rewind_accounting, start_turn_accounting

#: The layout of ``snapshot()``. 1: ``q``, ``run``, ``pattern_plugin_id``. 2: adds ``format`` and ``machines`` (the
#: state of each policy or workflow table). ``restore`` reads both and refuses a later one, never drops parts of it.
CHECKPOINT_FORMAT = 2

logger = logging.getLogger(__name__)

INTERRUPTED_BY_PAUSE = (
    "This call was interrupted by a pause. It may have executed; its outcome is unknown. "
    "Do not repeat it unless you have checked that it did not run."
)
INTERRUPTED_BY_ABORT = (
    "This call was interrupted by an abort. It may have executed; its outcome is unknown. "
    "Do not repeat it unless you have checked that it did not run."
)
INTERRUPTED_BY_ABANDON = (
    "This call was interrupted because the turn ran out of steps. It may have executed; its outcome is unknown. "
    "Do not repeat it unless you have checked that it did not run."
)
NOT_RUN_BY_INTERRUPTION = "This call did not run: the turn was interrupted before it was started."


def _strictness(answer: HitlResolve) -> int:
    """How much an answer refuses: an approval 0, a skip 1 (the call does not run, the turn goes on), the others 2
    (a block ends the turn, a terminate stops the session)."""
    if answer.resolution in {HitlResolveChoice.ALLOW, HitlResolveChoice.SCHEDULE}:
        return 0
    return 1 if answer.resolution == HitlResolveChoice.SKIP else 2


# Upper bound on evaluate_next iterations per transition to prevent runaway loops.
MAX_EVALUATE_STEPS = 8


def _load_design_pattern_plugin(pattern_plugin_id: str | None) -> DesignPatternPlugin:
    registry = get_registry()
    key = pattern_plugin_id or registry.default_for("design_pattern")
    info = registry.get("design_pattern", key) or registry.resolve_by_type("design_pattern", key)  # a deprecated alias
    if info is None:
        raise KeyError(f"unknown design pattern plugin: {key!r}")
    return info.load_class()()


@dataclass
class StepResult:
    egress: list[EgressSymbol] = field(default_factory=list)


@dataclass
class RuntimeKernel:
    """Synchronous kernel step; M_dp dispatches to registered pattern plugins."""

    q: QProduct = field(default_factory=QProduct)
    run: RunLedger = field(default_factory=RunLedger)
    config: KernelConfig = field(default_factory=KernelConfig)
    plugin: DesignPatternPlugin | None = None
    # The policy and workflow tables standing on the hooks of this agent, and the state of each. Saved in the
    # checkpoint (format 2) and put back with the rest of the state when a step is undone.
    policies: PolicySet = field(default_factory=PolicySet, compare=False, repr=False)
    _copy_warned: bool = field(default=False, init=False, repr=False, compare=False)
    _policy_chained: bool = field(default=False, init=False, repr=False, compare=False)
    _gate: PatternGate | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.plugin is None:
            self.plugin = _load_design_pattern_plugin(self.config.pattern_plugin_id)
        if self.policies.tables:
            self._stand_policies()
        if self.config.machine_events:
            machine_trace.enable(self.config.machine_events)
        if (validate := getattr(self.plugin, "validate_params", None)) is not None:  # optional on a plugin
            validate(self.config)  # a pattern that cannot run with its params is refused here, not mid-turn

    def _stand_policies(self) -> None:
        """Put the policy tables on the hooks of the governance chain (once; the chain reads the set as it is)."""
        if not self._policy_chained:
            from mas.runtime.boundary.gov.policy_machines import with_policies

            self.config = with_policies(self.config, self.policies)
            self._policy_chained = True

    def add_policy(self, machine: Any, **services: Any) -> None:
        """Add a policy or workflow table (a ``machine/v1`` with ``hooks``) to this kernel's hooks.

        ``services`` are what its effects use (the journal table takes ``journal=<store>``).
        """
        self.policies.services = {**self.policies.services, **services}
        self.policies.add(machine)
        self._stand_policies()

    def abandon_turn(self) -> None:
        """The driver gave up on the turn (its dispatch ceiling ran out): nothing of it stays open, human answers do.

        Every call it leaves unanswered gets an error row in the ledger, as an abort does, and a late result of
        one is dropped. Copy-on-write like a step: a snapshot that froze the state is not changed.
        """
        from mas.runtime.session.cow import writable

        self.q = writable(self.q)
        self.run = writable(self.run)
        parked = {int(h.ingress_return.get("correlation_id", 0)) for h in self.q.hitl_holds.values() if h.is_ingress}
        cancelled = [
            w.correlation_id for w in self.q.outbound_waits if w.kind == "TOOL" and w.correlation_id not in parked
        ]
        calls, slots, queued = dict(self.q.pending_tools_by_cid), dict(self.q.call_slots), list(self.q.queued_tools)
        end_turn(self.q, keep_holds=True)
        self._answer_interrupted(cancelled, {}, calls, slots, queued, INTERRUPTED_BY_ABANDON)

    def _answer_interrupted(
        self,
        cancelled: list[int],
        held: dict[int, Any],
        calls: dict[int, tuple[str, dict]],
        slots: dict[int, str],
        queued: list[dict],
        text: str,
    ) -> None:
        """Give every call a pause, an abort or an abandoned turn interrupted its answer in the ledger.

        A call without a result row makes the next model prompt invalid. The answer is an error row that says the
        outcome is unknown, never a normal result; if the real result arrives later it is dropped (see
        ``apply_engine_io_return``). The calls queued behind them never started: their row says so. Calls
        already answered are skipped, so a pause followed by an abort answers nothing twice.
        """
        answered = {r.correlation_id for r in self.run.events if r.response_kind in {"ERROR", "TOOL_RESULT"}}
        for cid in [*cancelled, *(c for c in held if c not in cancelled)]:
            if cid in answered:
                continue
            name, args = calls.get(cid, ("", {}))
            call_id = slots.get(cid, "")
            if cid in held:
                name, args, call_id = held[cid].tool_name, held[cid].tool_arguments, held[cid].call_id
            self.run.append_placeholder(
                cid=cid,
                text=text,
                tool_name=name,
                tool_arguments=args,
                call_id=call_id,
                response_kind="ERROR",
            )
            self.q.pending_tools_by_cid.pop(cid, None)
            self.q.call_slots.pop(cid, None)
        if self.q.queued_tools:
            return  # still queued behind a kept hold: they run, or are answered, later
        declared = {r.call_id for r in self.run.events if r.call_id and r.response_kind in {"ERROR", "TOOL_RESULT"}}
        for item in queued:
            if str(item.get("call_id") or "") in declared:
                continue
            self.run.append_placeholder(
                text=NOT_RUN_BY_INTERRUPTION,
                tool_name=str(item.get("tool_name") or ""),
                tool_arguments=dict(item.get("tool_arguments") or {}),
                call_id=str(item.get("call_id") or ""),
                response_kind="ERROR",
            )

    def _restore(self, saved: tuple[QProduct, tuple[int, int], dict[str, tuple]] | None) -> None:
        """Put the state and the ledger back to the snapshot a ``transition`` took when it began."""
        if saved is None:
            return  # no snapshot could be taken (see ``transition``): nothing to restore
        restore_state(self.q, saved[0])
        self.run.rewind(saved[1])
        self.policies.states.update(saved[2])
        rewind_accounting(self.config, self.run.allocated_high)

    def _snapshot(self) -> tuple[QProduct, tuple[int, int], dict[str, tuple]] | None:
        """A copy of the state and the ledger's mark, or None when the state cannot be copied.

        The snapshot is a deep copy, so every field of the state must be plain data. A design pattern that keeps
        a lock, a task or a client in ``dp_data`` would otherwise fail every step of the kernel. It is warned
        about once and the step runs without atomicity: that is worse than the rollback and better than no kernel.
        """
        try:
            return copy_state(self.q), self.run.mark(), dict(self.policies.states)
        except Exception as exc:  # noqa: BLE001 - copy.deepcopy raises whatever the held object raises
            if not self._copy_warned:
                self._copy_warned = True
                logger.warning(
                    "the kernel state cannot be copied (%s: %s): steps run without a rollback; keep plain data "
                    "(dicts, lists, numbers, strings) in dp_data",
                    type(exc).__name__,
                    exc,
                )
            return None

    def set_running_spec(self, spec: dict | None) -> None:
        """The session's running spec as of this step (read by governance; not part of the snapshot)."""
        self.q.running_spec = spec

    def transition(self, event: IngressSymbol) -> StepResult:
        """One atomic step; with ``engine.verify_machines`` the scheduler spec checks it afterwards (``shadow.py``)."""
        if not shadow.enabled(self.config):
            return self._transition(event)
        before = shadow.project(self.q)
        result = self._transition(event)
        with machine_trace.caused_by(type(event).__name__):  # the steps the spec takes for this event say so
            shadow.check(before, event, result.egress, self.q, self.plugin)
        return result

    def _transition(self, event: IngressSymbol) -> StepResult:
        """One atomic step. Whatever ends it idle (answer, block, pause) leaves no flow state behind.

        Atomic means the product state and the run ledger either take the whole step or stay as they were: an
        exception from a plugin or machine mid-step is re-raised after both are put back, so the next event
        meets a consistent kernel. (Effects outside them, such as a plugin's own counters, are not undone.)
        """
        # Local to this call: a nested or concurrent ``transition`` must not replace the snapshot of this one.
        saved = self._snapshot()
        gate = self._pattern_gate()
        if isinstance(event, OperatorSteerReceived) and self.q.ctrl == LifecycleState.RUNNING:
            if (refusal := gate.refused_steer(idle=self.q.dp == DpState.IDLE)) is not None:
                return StepResult(egress=[self._api_refusal(refusal)])
        try:
            result = self._step(event, lambda: self._restore(saved))
        except BaseException:
            self._restore(saved)
            raise
        if (refusal := gate.refused_symbol(result.egress)) is not None:
            # The pattern asked for what it did not declare: the step is undone as a failed pattern step is.
            self._restore(saved)
            if self.q.dp != DpState.IDLE:
                end_turn(self.q, keep_holds=True)
            return StepResult(egress=[self._api_refusal(refusal)])
        if self.q.dp == DpState.IDLE and not gov_is_hitl_pending(self.q):
            end_turn(self.q)
        return result

    def _pattern_gate(self) -> PatternGate:
        """The gate of the pattern the kernel runs, built once for it (a pattern set later gets its own)."""
        gate = self._gate
        if gate is None or gate.plugin is not self.plugin:
            gate = self._gate = PatternGate(
                self.plugin,
                probe=lambda: (self.q.dp, self.q.ctrl, tuple(self.q.hitl_holds), len(self.run.events)),
            )
        return gate

    @staticmethod
    def _api_refusal(refusal: Exception) -> RaiseBoundaryError:
        return RaiseBoundaryError(code="API_NOT_DECLARED", message=str(refusal), recoverable=True)

    def _step(self, event: IngressSymbol, rollback: Callable[[], None]) -> StepResult:
        from mas.runtime.machines.lifecycle import step_lifecycle
        from mas.runtime.session.cow import writable

        self.q = writable(self.q)
        self.run = writable(self.run)

        egress: list[EgressSymbol] = []
        pausing = isinstance(event, LifecyclePause) and self.q.ctrl == LifecycleState.RUNNING
        aborting = isinstance(event, LifecycleAbort) and self.q.ctrl != LifecycleState.STOPPED
        # A result parked in an ingress hold is answered already (its hold releases it); the others are cancelled.
        # An abort drops the holds, so it answers the parked results and the calls held before they ran as well.
        parked = {int(h.ingress_return.get("correlation_id", 0)) for h in self.q.hitl_holds.values() if h.is_ingress}
        cancelled = (
            [w.correlation_id for w in self.q.outbound_waits if w.kind == "TOOL" and w.correlation_id not in parked]
            if pausing
            else [w.correlation_id for w in self.q.outbound_waits if w.kind == "TOOL"]
            if aborting
            else []
        )
        calls = dict(self.q.pending_tools_by_cid)
        slots = dict(self.q.call_slots)
        held = (
            {h.request_id: h for h in self.q.hitl_holds.values() if not h.is_ingress and h.tool_name}
            if aborting
            else {}
        )
        queued = list(self.q.queued_tools)
        egress.extend(step_lifecycle(self.q, event))
        if (pausing and self.q.ctrl == LifecycleState.PAUSED) or (aborting and self.q.ctrl == LifecycleState.STOPPED):
            # A pause or an abort does not stop a tool that is already running, so the outcome of a call it
            # interrupted is unknown. The call still gets an answer in the ledger (a tool call without a result
            # makes the next model prompt invalid): an error row that says so, never a normal result. If the real
            # result arrives later it is dropped (see ``apply_engine_io_return``). A call held for a human answer
            # survives a pause (its hold is kept) but not an abort, which answers it the same way.
            self._answer_interrupted(
                cancelled, held, calls, slots, queued, INTERRUPTED_BY_PAUSE if pausing else INTERRUPTED_BY_ABORT
            )

        if self.q.ctrl != LifecycleState.RUNNING:
            # Paused or stopped: only lifecycle events move the kernel. Pause cancelled every wait but
            # kept the holds; a human answer to one is remembered and applied on resume, not now.
            if self.q.ctrl == LifecycleState.PAUSED and isinstance(event, (HitlResolve, HitlApprove)):
                self._defer_hitl_answer(event)
            return StepResult(egress=egress)

        if isinstance(event, LifecycleResume):
            # The held operations whose answer came while paused are released now, in request order, once.
            for request_id in sorted(self.q.hitl_holds):
                hold = self.q.hitl_holds.get(request_id)
                if hold is None or not hold.deferred:
                    continue
                answer = HitlResolve.model_validate(hold.deferred)
                hold.deferred = {}
                egress.extend(self._resolve_hitl(answer))
            return StepResult(egress=egress)

        if isinstance(event, OperatorSteerReceived):
            plugin = self.plugin
            if plugin is None:
                raise RuntimeError("kernel has no design pattern plugin")
            egress.extend(step_steer(self.q, event, plugin=plugin, config=self.config))
            if self.q.ctrl == LifecycleState.RUNNING:
                return StepResult(egress=egress)

        if isinstance(event, UserInputReceived) and self.q.dp == DpState.IDLE:
            # A new turn starts clean, whichever design pattern runs it.
            reset_turn_scope(self.q)
            start_turn_accounting(self.config)

        if isinstance(event, (HitlResolve, HitlApprove)):
            answer = self._as_resolve(event)
            if answer is None:
                egress.append(
                    RaiseBoundaryError(
                        code="HITL_APPROVE_AMBIGUOUS",
                        recoverable=True,
                        message="an approval without a request id is refused unless exactly one request is pending",
                    )
                )
            else:
                egress.extend(self._resolve_hitl(answer))
            return StepResult(egress=egress)

        assert self.plugin is not None
        egress.extend(step_design_pattern(self.plugin, self.q, self.run, event, config=self.config, rollback=rollback))
        if self.q.dp == DpState.EVALUATING:
            for _ in range(MAX_EVALUATE_STEPS):
                extra = self._evaluate_next(self.q, self.run, self.config)
                egress.extend(extra)
                if self.q.dp != DpState.EVALUATING:
                    break
        return StepResult(egress=egress)

    def _as_resolve(self, event: HitlResolve | HitlApprove) -> HitlResolve | None:
        """The answer for a request. A bare approval names no request, so it is taken only when exactly one is
        pending: with several, approving "the oldest" could approve a call nobody looked at."""
        if not isinstance(event, HitlApprove):
            return event
        if len(self.q.hitl_holds) != 1:
            logger.warning("HitlApprove names no request and %d are pending; refused", len(self.q.hitl_holds))
            return None
        return HitlResolve(request_id=gov_first_hold_id(self.q), resolution=HitlResolveChoice.SCHEDULE)

    def _defer_hitl_answer(self, event: HitlResolve | HitlApprove) -> None:
        answer = self._as_resolve(event)
        hold = self.q.hitl_holds.get(answer.request_id) if answer is not None else None
        if hold is None:
            if answer is not None:
                log_unanswerable_hitl(self.run, answer.request_id, "while paused")
            return
        if hold.deferred:
            # One answer per hold, as when running. The stricter answer wins, in either order (block over skip
            # over approval), so a refusal given during the pause cannot be undone by a later, milder answer.
            kept = HitlResolve.model_validate(hold.deferred)
            if _strictness(answer) > _strictness(kept):
                hold.deferred = answer.model_dump(mode="json")
                return
            logger.warning(
                "HITL request %s already has an answer (%s) while paused; ignoring %s",
                hold.request_id,
                kept.resolution.value,
                answer.resolution.value,
            )
            return
        hold.deferred = answer.model_dump(mode="json")

    def _resolve_hitl(self, event: HitlResolve) -> list[EgressSymbol]:
        egress = apply_hitl_resolve(
            self.q,
            self.run,
            event,
            config=self.config,
            evaluate=self._evaluate_loop,
        )
        if self.q.dp == DpState.EVALUATING:
            assert self.plugin is not None
            for _ in range(MAX_EVALUATE_STEPS):
                extra = self._evaluate_next(self.q, self.run, self.config)
                egress.extend(extra)
                if self.q.dp != DpState.EVALUATING:
                    break
        return egress

    def _evaluate_next(self, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        assert self.plugin is not None
        stopped = stop_if_passed(q, run, config)
        return stopped if stopped is not None else self.plugin.evaluate_next(q, run, config=config)

    def _evaluate_loop(self, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        assert self.plugin is not None
        out: list[EgressSymbol] = []
        for _ in range(MAX_EVALUATE_STEPS):
            extra = self._evaluate_next(q, run, config)
            out.extend(extra)
            if q.dp != DpState.EVALUATING:
                break
        return out

    def snapshot(self) -> dict:
        from mas.runtime.kernel.state_serialize import q_product_to_dict, run_to_dict

        return {
            "format": CHECKPOINT_FORMAT,
            "q": q_product_to_dict(self.q),
            "run": run_to_dict(self.run),
            "pattern_plugin_id": self.config.pattern_plugin_id,
            "machines": self.policies.encode(),
        }

    def freeze_cow(self):
        from mas.runtime.session.cow import freeze_kernel

        return freeze_kernel(self)

    def restore(self, data: dict) -> None:
        from mas.runtime.kernel.state_serialize import (
            CheckpointVersionError,
            q_product_from_dict,
            run_from_dict,
        )

        fmt = data.get("format", 1)  # a checkpoint written before the field is format 1: no policy tables
        if fmt not in (1, CHECKPOINT_FORMAT):
            raise CheckpointVersionError(
                f"this checkpoint is format {fmt}; this version reads formats 1 and {CHECKPOINT_FORMAT}"
            )
        self.policies.decode(data.get("machines", {}))
        self.q = q_product_from_dict(data["q"])
        self.run = run_from_dict(data["run"])
        rewind_accounting(self.config, self.run.allocated_high)
