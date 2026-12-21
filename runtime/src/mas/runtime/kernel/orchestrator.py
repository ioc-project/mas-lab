#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure Mealy kernel orchestrator — transition(Σ_in) → list[Σ_out]."""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.boundary.pattern_gate import PatternGate
from mas.runtime.kernel.bus import AccountTurn, Failed, PatternEvaluate, PatternHandle, PatternSteer
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import Carrier
from mas.runtime.kernel.hitl_step import apply_hitl_resolve, defer_hitl_answer
from mas.runtime.kernel.ingress_step import stop_if_passed
from mas.runtime.kernel.ledger import Ledger
from mas.runtime.kernel.state import (
    DpState,
    LifecycleState,
    QProduct,
    RunLedger,
    end_turn,
    reset_turn_scope,
)
from mas.runtime.machines import steps
from mas.runtime.machines import trace as machine_trace
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin, uses_first_api, warn_if_first_api
from mas.runtime.machines.gov import gov_first_hold_id, gov_is_hitl_pending
from mas.runtime.machines.policy import PolicySet
from mas.runtime.registry import get_registry
from mas.runtime.schema.egress import EgressSymbol, RaiseBoundaryError, RequestCtxAssembly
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
from mas.runtime.state.accounting import rewind_accounting

#: The layout of ``snapshot()``. 1: ``q``, ``run``, ``pattern_plugin_id``. 2: adds ``format`` and ``machines`` (the
#: state of each policy or workflow table). ``restore`` reads both and refuses a later one, never drops parts of it.
CHECKPOINT_FORMAT = 2

logger = logging.getLogger(__name__)
_instances = itertools.count(1)

_CONTROL_EVENTS = {
    LifecyclePause: "pause",
    LifecycleResume: "resume",
    LifecycleAbort: "abort",
    OperatorSteerReceived: "steer",
}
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


# Upper bound on evaluate_next iterations per transition to prevent runaway loops.
MAX_EVALUATE_STEPS = 8


def _load_design_pattern_plugin(pattern_plugin_id: str | None) -> DesignPatternPlugin:
    registry = get_registry()
    key = pattern_plugin_id or registry.default_for("design_pattern")
    info = registry.get("design_pattern", key) or registry.resolve_by_type("design_pattern", key)  # a deprecated alias
    if info is None:
        raise KeyError(f"unknown design pattern plugin: {key!r}")
    return info.load_class()()


_HOLD = {True: "pending", False: "none"}


class _Control(Carrier, events=("pause", "resume", "abort", "steer", "abandon", "fault", "halted", "ambiguous")):
    """Carries out the rows of the lifecycle events, a steer, a turn given up and a pattern that raised.

    A step reads the kernel as the steps before it left it: ``survey_*`` runs before the turn ends, ``answer_*``
    after, so what an interrupted call needs is read once, in the row's order.
    """

    def __init__(self, kernel: RuntimeKernel, event: IngressSymbol | None, error: BaseException | None = None) -> None:
        super().__init__(kernel.q, kernel.run, kernel.config)
        self.kernel, self.event, self.error = kernel, event, error
        self.cancelled: list[int] = []
        self.held: dict[int, Any] = {}
        self.calls: dict[int, tuple[str, dict]] = {}
        self.slots: dict[int, str] = {}
        self.queued: tuple[dict, ...] = ()

    def _survey(self, *, aborting: bool) -> None:
        # A result parked in an ingress hold is answered already (its hold releases it); an abort drops the holds,
        # so it answers the parked results and the calls held before they ran as well.
        q = self.q
        parked = {int(h.ingress_return.get("correlation_id", 0)) for h in q.holds.by_id.values() if h.is_ingress}
        self.cancelled = [
            w.correlation_id for w in q.calls.waits if w.kind == "TOOL" and (aborting or w.correlation_id not in parked)
        ]
        if aborting:
            self.held = {h.request_id: h for h in q.holds.by_id.values() if not h.is_ingress and h.tool_name}
        self.calls, self.slots, self.queued = q.calls.by_cid, q.calls.slots, q.calls.queued

    def do_survey_pause(self) -> None:
        self._survey(aborting=False)

    def do_survey_abort(self) -> None:
        self._survey(aborting=True)

    def do_end_turn(self) -> None:
        end_turn(self.q)

    def do_end_turn_keep_holds(self) -> None:
        end_turn(self.q, keep_holds=True)

    def _answer(self, text: str) -> None:
        """Give every call a pause, an abort or an abandoned turn interrupted its answer (``ledger.interrupted``).

        Such a call may have executed, so the answer is an error row that says its outcome is unknown, never a normal
        result: a tool call without a result makes the next model prompt invalid. A real result arriving later is
        dropped (see ``apply_engine_io_return``). A call held for a human answer survives a pause (its hold is kept)
        but not an abort, which answers it the same way.
        """
        done = self.run.interrupted(
            cancelled=tuple(self.cancelled),
            held=tuple((c, h.tool_name, h.tool_arguments, h.call_id) for c, h in self.held.items()),
            calls=self.calls,
            slots=self.slots,
            queued=self.queued,
            still_queued=bool(self.q.calls.queued),
            text=text,
            not_run=NOT_RUN_BY_INTERRUPTION,
        )
        for cid in done:
            self.q.apply("calls", "forget", cid=cid)

    def do_answer_pause(self) -> None:
        self._answer(INTERRUPTED_BY_PAUSE)

    def do_answer_abort(self) -> None:
        self._answer(INTERRUPTED_BY_ABORT)

    def do_answer_abandon(self) -> None:
        self._answer(INTERRUPTED_BY_ABANDON)

    def do_ack(self) -> None:
        self.say_noop()

    def do_release_deferred(self) -> None:
        # The held operations whose answer came while paused are released now, in request order, once.
        for request_id in sorted(self.q.holds.by_id):
            deferred = self.q.apply("holds", "undefer", request_id=request_id)
            if deferred:
                self.out.extend(self.kernel._resolve_hitl(HitlResolve.model_validate(deferred)))

    def do_reset_turn(self) -> None:
        reset_turn_scope(self.q)

    def do_pattern_steer(self) -> None:
        nxt = self.config.bus.ask(PatternSteer(self.kernel.plugin, self.q, self.event))
        self.q.dp = nxt if nxt is not None else DpState.CTX_BUILD

    def do_ctx_collecting(self) -> None:
        self.q.peer("ctx_collecting")

    def say_steer_refused(self) -> None:
        self.out.append(
            RaiseBoundaryError(
                code="STEER_REFUSED",
                recoverable=True,
                message="a human answer is pending; answer it before steering",
            )
        )

    def say_request_ctx(self) -> None:
        self.out.append(RequestCtxAssembly(collect_id=self.event.steer_id, operator_context=self.event.context_text))

    def say_approve_ambiguous(self) -> None:
        self.out.append(
            RaiseBoundaryError(
                code="HITL_APPROVE_AMBIGUOUS",
                recoverable=True,
                message="an approval without a request id is refused unless exactly one request is pending",
            )
        )

    def say_plugin_error(self) -> None:
        exc = self.error
        self.out.append(
            RaiseBoundaryError(code="PLUGIN_ERROR", message=str(exc) or exc.__class__.__name__, recoverable=True)
        )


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
    # Which kernel a ``machine_step`` event belongs to (``<agent id>:<number>``); a session may name it itself.
    instance: str = field(default="", compare=False)
    _copy_warned: bool = field(default=False, init=False, repr=False, compare=False)
    _policy_chained: bool = field(default=False, init=False, repr=False, compare=False)
    _gate: PatternGate | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.plugin is None:
            self.plugin = _load_design_pattern_plugin(self.config.pattern_plugin_id)
        if self.policies.tables:
            self._stand_policies()
        if not self.instance:
            self.instance = f"{self.config.agent_id}:{next(_instances)}"
        if self.config.machine_events:
            machine_trace.enable(self.config.machine_events)
        if self.config.machine_events or self.config.require_proofs != "off":
            self._say_machines_loaded()
        warn_if_first_api(self.plugin)
        if (validate := getattr(self.plugin, "validate_params", None)) is not None:  # optional on a plugin
            validate(self.config)  # a pattern that cannot run with its params is refused here, not mid-turn

    def _say_machines_loaded(self) -> None:
        """The event ``machines_loaded`` (the tables this kernel runs, the digest and the proof state of each), and
        what ``engine.require_proofs`` says about a table nobody has checked."""
        from mas.runtime.machines import proof, spec
        from mas.runtime.xdg import mas_config_dir

        scheduler = spec.load("dp_scheduler")
        tables = [scheduler, *self.policies.tables.values()]
        keys = proof.trusted_keys(mas_config_dir() / "trusted-keys.yaml")
        states = {scheduler.name: proof.check(scheduler, proof.certificate_path(scheduler, spec.SPECS), keys)}
        states.update({m.name: proof.check(m, None, keys) for m in tables[1:]})
        for problem in proof.enforce(states, self.config.require_proofs):
            if self.config.require_proofs == "refuse":
                raise ValueError(f"engine.require_proofs is refuse and a table is not proven: {problem}")
            logger.warning("a table of this kernel is not proven (engine.require_proofs: warn): %s", problem)
        machine_trace.loaded(self.instance, tables, proofs={name: p.state for name, p in states.items()})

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
        if self.config.machine_events:
            self._say_machines_loaded()  # the tables on the hooks changed: the event says the new set

    def abandon_turn(self) -> None:
        """The driver gave up on the turn (its dispatch ceiling ran out): nothing of it stays open, human answers do.

        Every call it leaves unanswered gets an error row in the ledger, as an abort does, and a late result of
        one is dropped (the row ``abandon`` of ``kernel.yaml``). A snapshot taken before holds values this changes by
        making new ones.
        """
        with machine_trace.in_instance(self.instance):
            self._carry(None, "abandon")

    def _restore(self, saved: tuple[QProduct, Ledger, dict[str, tuple]] | None) -> None:
        """Put the state and the ledger back to the snapshot a ``transition`` took when it began."""
        if saved is None:
            return  # no snapshot could be taken (see ``transition``): nothing to restore
        self.q.rewind(saved[0])
        self.run.rewind(saved[1])
        self.policies.states.update(saved[2])
        rewind_accounting(self.config, self.run.allocated_high)

    def _snapshot(self) -> tuple[QProduct, Ledger, dict[str, tuple]] | None:
        """A copy of the state and the ledger's value, or None when the state cannot be copied.

        Every field of the state is a value that nothing can change. The data of a design pattern is one too, unless
        the pattern is of the first plugin API, which changes it in place: that data is copied deep, so it must be
        plain data. A pattern that keeps a lock, a task or a client in ``dp_data`` would otherwise fail every step of
        the kernel. It is warned about once and the step runs without atomicity: that is worse than the rollback
        and better than no kernel.
        """
        try:
            return self.q.mark(deep=uses_first_api(type(self.plugin))), self.run.mark(), dict(self.policies.states)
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
        """One atomic step; with ``engine.machine_events`` the scheduler specs say what step it was (``steps.py``)."""
        if machine_trace.enabled():
            with machine_trace.in_instance(self.instance):
                return self._observed(event)
        return self._transition(event)

    def _observed(self, event: IngressSymbol) -> StepResult:
        before = steps.project(self.q)
        with machine_trace.caused_by(type(event).__name__):  # the rows and the steps of this event say so
            result = self._transition(event)
            steps.observe(before, event, result.egress, self.q, self.plugin)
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
                probe=lambda: (self.q.dp, self.q.ctrl, tuple(self.q.holds.by_id), len(self.run.events)),
            )
        return gate

    @staticmethod
    def _api_refusal(refusal: Exception) -> RaiseBoundaryError:
        return RaiseBoundaryError(code="API_NOT_DECLARED", message=str(refusal), recoverable=True)

    def _carry(self, event: IngressSymbol | None, *key: str, error: BaseException | None = None) -> list[EgressSymbol]:
        """Carry out the row of ``kernel.yaml`` that ``key`` (the table, then its facts) names; return what it sends."""
        control = _Control(self, event, error)
        control.carry(*key)
        return control.out

    def _control(self, name: str, event: IngressSymbol) -> list[EgressSymbol]:
        """A lifecycle event or a steer: the facts its row reads are the state before it (the table decides)."""
        q = self.q
        if name == "steer" and q.ctrl == LifecycleState.RUNNING and self.plugin is None:
            raise RuntimeError("kernel has no design pattern plugin")
        phase = "idle" if q.dp == DpState.IDLE else "busy"
        return self._carry(event, name, q.ctrl.name.lower(), phase, _HOLD[gov_is_hitl_pending(q)])

    def _step(self, event: IngressSymbol, rollback: Callable[[], None]) -> StepResult:

        egress: list[EgressSymbol] = []
        name = _CONTROL_EVENTS.get(type(event))
        if name is not None:
            egress.extend(self._control(name, event))

        if self.q.ctrl != LifecycleState.RUNNING:
            # Paused or stopped: only lifecycle events move the kernel. Pause cancelled every wait but
            # kept the holds; a human answer to one is remembered and applied on resume, not now. Any other
            # arrival is ignored, and the row ``halted`` says so.
            if name is None and not self._defer_hitl_answer(event):
                self._carry(event, "halted", self.q.ctrl.name.lower())
            return StepResult(egress=egress)

        if name in ("resume", "steer"):
            return StepResult(egress=egress)  # the table did all of it (kernel.yaml)

        if isinstance(event, UserInputReceived) and self.q.dp == DpState.IDLE:
            # A new turn starts clean, whichever design pattern runs it.
            reset_turn_scope(self.q)
            self.config.bus.ask(AccountTurn())

        if isinstance(event, (HitlResolve, HitlApprove)):
            answer = self._as_resolve(event)
            if answer is None:
                egress.extend(self._carry(event, "ambiguous"))
            else:
                egress.extend(self._resolve_hitl(answer))
            return StepResult(egress=egress)

        assert self.plugin is not None
        egress.extend(self._pattern_step(event, rollback))
        if self.q.dp == DpState.EVALUATING:
            for _ in range(MAX_EVALUATE_STEPS):
                extra = self._evaluate_next(self.q, self.run, self.config)
                egress.extend(extra)
                if self.q.dp != DpState.EVALUATING:
                    break
        return StepResult(egress=egress)

    def _pattern_step(self, event: IngressSymbol, rollback: Callable[[], None]) -> list[EgressSymbol]:
        """The design pattern takes the event. When it fails midway the step is undone first (the waits the event
        consumed reopen, and the engine will not answer them again), then the row ``fault`` says what ends."""
        answer = self.config.bus.ask(PatternHandle(self.plugin, self.q, self.run, event))
        if not isinstance(answer, Failed):
            return answer
        rollback()
        return self._carry(None, "fault", "idle" if self.q.dp == DpState.IDLE else "busy", error=answer.error)

    def _as_resolve(self, event: HitlResolve | HitlApprove) -> HitlResolve | None:
        """The answer for a request. A bare approval names no request, so it is taken only when exactly one is
        pending: with several, approving "the oldest" could approve a call nobody looked at."""
        if not isinstance(event, HitlApprove):
            return event
        if len(self.q.holds.by_id) != 1:
            logger.warning("HitlApprove names no request and %d are pending; refused", len(self.q.holds.by_id))
            return None
        return HitlResolve(request_id=gov_first_hold_id(self.q), resolution=HitlResolveChoice.SCHEDULE)

    def _defer_hitl_answer(self, event: IngressSymbol) -> bool:
        """A human answer to a paused kernel is kept on its hold (the table ``deferred``); False if it is not one."""
        if self.q.ctrl != LifecycleState.PAUSED or not isinstance(event, (HitlResolve, HitlApprove)):
            return False
        answer = self._as_resolve(event)
        if answer is None:
            return False
        defer_hitl_answer(self.q, self.run, answer)
        return True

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
        return stopped if stopped is not None else config.bus.ask(PatternEvaluate(self.plugin, q, run))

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
        from mas.runtime.session.cow import capture_kernel

        return capture_kernel(self)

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
