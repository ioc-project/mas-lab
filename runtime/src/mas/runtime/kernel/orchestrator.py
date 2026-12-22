#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure Mealy kernel orchestrator — transition(Σ_in) → list[Σ_out]."""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.edge.bus import AccountTurn, Failed, PatternEvaluate, PatternHandle, PatternSteer
from mas.runtime.edge.pattern_gate import PatternGate
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.control import YES, Carrier
from mas.runtime.kernel.hitl_step import apply_hitl_resolve, as_resolve
from mas.runtime.kernel.ingress_step import stop_if_passed
from mas.runtime.kernel.ledger import Ledger
from mas.runtime.kernel.state import (
    DpState,
    LifecycleState,
    QProduct,
    RunLedger,
    end_turn,
)
from mas.runtime.machines import steps
from mas.runtime.machines import trace as machine_trace
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.machines.gov import gov_is_hitl_pending
from mas.runtime.machines.policy import PolicySet
from mas.runtime.registry import get_registry
from mas.runtime.schema.egress import EgressSymbol, RaiseBoundaryError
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
#: The fact ``arrival`` of the row ``route``, by the kind of symbol (what no entry names is ``other``).
_ARRIVALS = {UserInputReceived: "input", HitlResolve: "answer", HitlApprove: "approval"}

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
_PHASE = {True: "idle", False: "busy"}
_CTRL = {state: state.name.lower() for state in LifecycleState}


class _Control(Carrier, events=("pause", "resume", "abort", "steer", "abandon", "fault", "route")):
    """Carries out the rows of the lifecycle events, a steer, a turn given up, a pattern that raised and the arrival
    that follows them (``route``).

    A step reads the kernel as the steps before it left it: ``survey_*`` runs before the turn ends, ``answer_*``
    after, so what an interrupted call needs is read once, in the row's order (the table keeps it on the carrier).
    """

    answer: HitlResolve | None = None  # the human answer a row of ``route`` takes
    rollback: Callable[[], None] | None = None  # puts the step back, for a pattern that raised

    def __init__(
        self,
        kernel: RuntimeKernel,
        event: IngressSymbol | None,
        error: BaseException | None = None,
        rollback: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(kernel.q, kernel.run, kernel.config)
        self.kernel, self.event, self.error, self.rollback = kernel, event, error, rollback

    def do_release_deferred(self) -> None:
        # The held operations whose answer came while paused are released now, in request order, once.
        for request_id in sorted(self.q.holds.by_id):
            deferred = self.q.apply("holds", "undefer", request_id=request_id)
            if deferred:
                self.out.extend(self.kernel._resolve_hitl(HitlResolve.model_validate(deferred)))

    def do_pattern_steer(self) -> None:
        nxt = self.config.bus.ask(PatternSteer(self.kernel.plugin, self.q, self.event))
        self.q.dp = nxt if nxt is not None else DpState.CTX_BUILD

    def do_resolve(self) -> None:
        """A human answer to a hold: the hold decides (the table ``answer``), then the pattern evaluates."""
        self.out.extend(self.kernel._resolve_hitl(as_resolve(self.q, self.event)))

    def do_account_turn(self) -> None:
        self.config.bus.ask(AccountTurn())

    def do_pattern(self) -> None:
        """The design pattern takes the event, then evaluates while the turn is."""
        assert self.kernel.plugin is not None and self.rollback is not None
        self.out.extend(self.kernel._pattern_step(self.event, self.rollback))
        self.out.extend(self.kernel._settle())


def cancelled_waits(q: QProduct, aborting: bool) -> tuple[int, ...]:
    """The tool calls a pause or an abort cuts off: a result parked in an ingress hold is answered already (its hold
    releases it); an abort drops the holds, so it answers the parked results as well."""
    parked = {int(h.ingress_return.get("correlation_id", 0)) for h in q.holds.by_id.values() if h.is_ingress}
    return tuple(
        w.correlation_id for w in q.calls.waits if w.kind == "TOOL" and (aborting or w.correlation_id not in parked)
    )


def held_calls(q: QProduct) -> tuple[tuple[int, str, dict, str], ...]:
    """The calls held for a human before they ran, as ``(id, tool, arguments, declared call)`` (an abort answers them;
    a pause keeps the question)."""
    return tuple(
        (h.request_id, h.tool_name, h.tool_arguments, h.call_id)
        for h in q.holds.by_id.values()
        if not h.is_ingress and h.tool_name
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
            from mas.runtime.machines.policy_gov import with_policies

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

    def _restore(self, saved: tuple[QProduct, Ledger, dict[str, tuple]]) -> None:
        """Put the state and the ledger back to the snapshot a ``transition`` took when it began."""
        self.q.rewind(saved[0])
        self.run.rewind(saved[1])
        self.policies.states.update(saved[2])
        rewind_accounting(self.config, self.run.allocated_high)

    def _snapshot(self) -> tuple[QProduct, Ledger, dict[str, tuple]]:
        """The state and the ledger's value as they are now. Every field of the state is a value that nothing can
        change, the data of a design pattern included (``decide`` returns a new one), so a mark shares them."""
        return self.q.mark(), self.run.mark(), dict(self.policies.states)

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

    def _step(self, event: IngressSymbol, rollback: Callable[[], None]) -> StepResult:
        """A lifecycle event is the row of its own (the facts it reads are the state before it); any other arrival is
        the row ``route``."""
        q, carrier = self.q, _Control(self, event, rollback=rollback)
        if (name := _CONTROL_EVENTS.get(type(event))) is not None:
            if name == "steer" and q.ctrl == LifecycleState.RUNNING and self.plugin is None:
                raise RuntimeError("kernel has no design pattern plugin")
            carrier.carry(name, _CTRL[q.ctrl], _PHASE[q.dp == DpState.IDLE], _HOLD[gov_is_hitl_pending(q)])
            return StepResult(egress=carrier.out)
        carrier.carry(
            "route",
            _CTRL[q.ctrl],
            _ARRIVALS.get(type(event), "other"),
            _PHASE[q.dp == DpState.IDLE],
            YES[len(q.holds.by_id) == 1],
        )
        return StepResult(egress=carrier.out)

    def _pattern_step(self, event: IngressSymbol, rollback: Callable[[], None]) -> list[EgressSymbol]:
        """The design pattern takes the event. When it fails midway the step is undone first (the waits the event
        consumed reopen, and the engine will not answer them again), then the row ``fault`` says what ends."""
        answer = self.config.bus.ask(PatternHandle(self.plugin, self.q, self.run, event))
        if not isinstance(answer, Failed):
            return answer
        rollback()
        return self._carry(None, "fault", _PHASE[self.q.dp == DpState.IDLE], error=answer.error)

    def _resolve_hitl(self, event: HitlResolve) -> list[EgressSymbol]:
        egress = apply_hitl_resolve(self.q, self.run, event, config=self.config, evaluate=self._evaluate_loop)
        return egress + self._settle()

    def _settle(self) -> list[EgressSymbol]:
        """The pattern evaluates while the turn is evaluating (at most ``MAX_EVALUATE_STEPS`` times)."""
        return self._evaluate_loop(self.q, self.run, self.config) if self.q.dp == DpState.EVALUATING else []

    def _evaluate_loop(self, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        assert self.plugin is not None
        out: list[EgressSymbol] = []
        for _ in range(MAX_EVALUATE_STEPS):
            stopped = stop_if_passed(q, run, config)
            out.extend(stopped if stopped is not None else config.bus.ask(PatternEvaluate(self.plugin, q, run)))
            if q.dp != DpState.EVALUATING:
                break
        return out

    def snapshot(self) -> dict:
        from mas.runtime.edge.state_serialize import q_product_to_dict, run_to_dict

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
        from mas.runtime.edge.state_serialize import (
            CheckpointVersionError,
            q_product_from_dict,
            run_from_dict,
        )

        fmt = data.get("format")
        if fmt != CHECKPOINT_FORMAT:
            raise CheckpointVersionError(
                f"this checkpoint is format {fmt or 'unnumbered (older)'}; this version reads format "
                f"{CHECKPOINT_FORMAT} only, and an older checkpoint cannot be loaded"
            )
        self.policies.decode(data.get("machines", {}))
        self.q = q_product_from_dict(data["q"])
        self.run = run_from_dict(data["run"])
        rewind_accounting(self.config, self.run.allocated_high)
