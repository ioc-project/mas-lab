#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Base class for deterministic design-pattern plugins.

The turn state of a pattern (who takes part, the task, how far the turn got, its params) is plain data in
``q.dp_data``, not on the plugin: a checkpoint carries it, a kernel restored with a new plugin instance continues
the turn, and the kernel's rollback of a failed step undoes it with the rest of the product state.

A pattern reads the replies of its delegates by agent (:meth:`_DeterministicBase._replies`), each with the
outcome the kernel recorded: an answer, a failure (the call ran and failed) or a refusal (the call did not run).
"""

from __future__ import annotations

import logging
import string
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

from mas.runtime.boundary.delegation.policy import (
    delegate_tool_name,
    delegation_targets,
    parse_delegate_tool_name,
    reachable_peers,
    unavailable_peers,
)
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.ingress_step import apply_engine_io_return
from mas.runtime.kernel.state import DpState, QProduct, ResultOutcome, RunLedger
from mas.runtime.machines.context import ctx_on_assembly_complete, ctx_on_user_input
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EgressSymbol, EmitClientResponse, NoOp, RequestCtxAssembly
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    IngressSymbol,
    UserInputReceived,
)

logger = logging.getLogger(__name__)


@dataclass
class _TurnState:
    """One turn of a deterministic pattern. Plain data: it is stored in ``q.dp_data``."""

    participants: list[str] = field(default_factory=list)
    original_task: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    next_idx: int = 0
    round_num: int = 1
    # Highest ledger seq when this turn's context was assembled: rows after it belong to this turn.
    ledger_mark: int = 0
    # Highest ledger seq before the current round was sent: the rows after it answer that round.
    round_mark: int = 0


@dataclass(frozen=True)
class DelegateReply:
    """The reply of one delegate, with the outcome the kernel recorded for the call."""

    agent: str
    text: str
    outcome: ResultOutcome

    @property
    def answered(self) -> bool:
        return self.outcome == "answer"


def check_template(name: str, template: str, allowed: frozenset[str]) -> None:
    """Refuse a prompt template that uses a placeholder the pattern does not fill (``{{`` is a literal brace)."""
    try:
        used = {fname for _, fname, _, _ in string.Formatter().parse(template) if fname is not None}
    except ValueError as exc:
        raise ValueError(f"params.{name}: {exc}") from exc
    unknown = sorted(used - allowed)
    if unknown:
        raise ValueError(f"params.{name} uses {unknown}; it can use {sorted(allowed)}")


# Params every pattern may be given: the kernel reads them (the dispatch-loop cap, extra CoT passes, parallel tools).
KERNEL_PARAMS = frozenset({"max_steps", "max_cot_pass", "parallel", "strict_params"})

_warned_unknown: set[tuple[str, tuple[str, ...]]] = set()


def refuse_unknown_params(
    plugin_id: str, config: KernelConfig, known: Any, *, strict_by_default: bool = True
) -> dict[str, Any]:
    """The params the agent spec gives the pattern; ValueError when one is not in ``known`` (the names it reads).

    ``params.strict_params`` overrides *strict_by_default*. A pattern that never checked its params before passes
    ``strict_by_default=False``: an unknown param is then logged once as a warning and the spec still runs, so an
    existing spec is not refused (at start, resume or fork) until it asks for ``strict_params: true``.
    """
    spec = config.agent_spec if isinstance(config.agent_spec, dict) else {}
    binding = spec.get("design_pattern")
    given = binding.get("params") if isinstance(binding, dict) else None
    given = dict(given) if isinstance(given, dict) else {}
    allowed = set(known) | KERNEL_PARAMS
    unknown = sorted(str(k) for k in set(given) - allowed)
    if unknown:
        message = f"{plugin_id}: unknown params {unknown} (known: {sorted(allowed)})"
        if bool(given.get("strict_params", strict_by_default)):
            raise ValueError(message)
        if (plugin_id, tuple(unknown)) not in _warned_unknown:
            _warned_unknown.add((plugin_id, tuple(unknown)))
            logging.getLogger(__name__).warning("%s; ignored (set params.strict_params: true to refuse them)", message)
    return given


class _DeterministicBase(DesignPatternPlugin):
    """Base class for all deterministic (non-LLM-driven) collaboration patterns.

    A subclass implements :meth:`_advance` on its turn state; ``State`` names the state class when it adds fields.
    ``PARAMS`` are the pattern's params with their defaults (an unknown param is refused when the turn starts);
    :meth:`_check_params` can check them further against the turn's participants. ``raw_params`` names the
    prompt templates among them.
    """

    plugin_id = "deterministic_base@v1"
    mode: str = "single"
    STEER_MODES = frozenset({"after"})
    #: It sends calls to its participants (a participant that runs its own loop asks the model), and takes a steer
    #: that starts a turn, not one in the middle of a turn.
    USES = frozenset({"model.call", "tools.call", "steer.interrupt"})
    State: ClassVar[type[_TurnState]] = _TurnState
    PARAMS: ClassVar[dict[str, Any]] = {}
    # Params a parent state machine passes as written (prompt templates with this pattern's own placeholders).
    raw_params: ClassVar[frozenset[str]] = frozenset()

    def __init__(self) -> None:
        # How deep this pattern runs inside another pattern (0: it is the agent's own pattern). Not turn state:
        # the parent sets it whenever it makes the instance. It names the key of the turn state in ``q.dp_data``.
        self._depth = 0

    # --- State: plain data in q.dp_data ---

    def _state_key(self) -> str:
        return "turn" + (f"_{self._depth}" if self._depth else "")

    def _state(self, q: QProduct) -> _TurnState:
        data = q.dp_data.get(self._state_key())
        return self.State(**data) if isinstance(data, dict) else self.State()

    def _save(self, q: QProduct, st: _TurnState) -> None:
        q.dp_data[self._state_key()] = asdict(st)

    def _start(
        self, q: QProduct, participants: list[str], task: str, params: dict[str, Any] | None = None
    ) -> _TurnState:
        """A fresh turn state on ``q``."""
        st = self.State(participants=list(participants), original_task=task, params=dict(params or {}))
        self._save(q, st)
        return st

    # --- Params ---

    def _params(self, config: KernelConfig, participants: list[str]) -> dict[str, Any]:
        """The pattern's params from the agent spec over ``PARAMS``; raises ValueError on an unknown one."""
        spec = config.agent_spec if isinstance(config.agent_spec, dict) else {}
        binding = spec.get("design_pattern")
        given = binding.get("params") if isinstance(binding, dict) else None
        given = dict(given) if isinstance(given, dict) else {}
        unknown = sorted(set(given) - set(self.PARAMS) - KERNEL_PARAMS)
        if unknown:
            known = sorted(self.PARAMS) or "none"
            raise ValueError(f"{self.plugin_id}: unknown params {unknown} (known: {known})")
        params = {**self.PARAMS, **{k: v for k, v in given.items() if k in self.PARAMS}}
        self._check_params(params, participants)
        return params

    def validate_params(self, config: KernelConfig) -> None:
        """Refuse unknown params, and params that name no peer, when the kernel is configured."""
        participants = self._participants_from_spec(config)
        if participants:
            self._params(config, participants)

    def _check_params(self, params: dict[str, Any], participants: list[str]) -> None:
        """Override to check the params against the turn's participants; raise ValueError to refuse them."""

    @staticmethod
    def _role(params: dict[str, Any], key: str, participants: list[str]) -> str:
        """The agent a role param names; it must be one of this turn's participants."""
        agent = str(params.get(key) or "").strip()
        if not agent:
            raise ValueError(f"params.{key} must name the agent that plays this role (one of {participants})")
        if agent not in participants:
            raise ValueError(
                f"params.{key} is {agent!r}, which is not an agent this entry delegates to ({participants})"
            )
        return agent

    # --- Replies ---

    @staticmethod
    def _delegate_tool_name(agent_id: str) -> str:
        return delegate_tool_name(agent_id)

    @staticmethod
    def _transcript(run: RunLedger, since: int) -> list[DelegateReply]:
        """Every delegate reply in the rows after ledger seq ``since``, in call order.

        A row is attributed by the delegate tool it answers (``row.tool_name``), never by position, and keeps
        the kernel's outcome: an answer, a failure or a refusal. An agent that spoke twice appears twice.
        """
        rows = sorted((r for r in run.events if r.seq > since), key=lambda r: r.correlation_id)
        out: list[DelegateReply] = []
        for row in rows:
            if row.response_kind not in ("TOOL_RESULT", "ERROR"):
                continue
            agent = parse_delegate_tool_name(row.tool_name)
            if agent is None:
                continue
            out.append(DelegateReply(agent=agent, text=row.text.strip(), outcome=row.outcome))
        return out

    @classmethod
    def _replies(cls, run: RunLedger, since: int) -> dict[str, DelegateReply]:
        """The last reply of each delegate in the rows after ledger seq ``since``, by agent, in call order."""
        out: dict[str, DelegateReply] = {}
        for reply in cls._transcript(run, since):
            out.pop(reply.agent, None)
            out[reply.agent] = reply
        return out

    @staticmethod
    def _label(reply: DelegateReply) -> str:
        """``=== agent ===`` and the answer; a failure or refusal says so in the heading."""
        head = reply.agent if reply.answered else f"{reply.agent} ({reply.outcome})"
        return f"=== {head} ===\n{reply.text}"

    @classmethod
    def _labelled(cls, replies: list[DelegateReply]) -> str:
        return "\n\n".join(cls._label(r) for r in replies)

    # --- Ending a turn ---

    def _no_participants(self, q: QProduct) -> list[EgressSymbol]:
        """Return an early-exit response when no participants are configured."""
        logger.warning(
            "%s has no participants: this agent declares no available peers (spec.communication.peers).",
            self.plugin_id,
        )
        return self._finish(q, "Deterministic run complete (no participants).")

    def _finish(self, q: QProduct, txt: str) -> list[EgressSymbol]:
        """Mark the turn complete and emit the final response to the client."""
        q.dp = DpState.IDLE
        q.scheduled_egress = "NONE"
        return [EmitClientResponse(content=txt, finish_reason="stop")]

    # --- Protocol implementation (identical for all deterministic patterns) ---

    def handle_event(
        self,
        q: QProduct,
        run: RunLedger,
        event: IngressSymbol,
        *,
        config: KernelConfig,
    ) -> list[EgressSymbol]:
        if isinstance(event, UserInputReceived) and q.dp == DpState.IDLE:
            self._start(q, self._participants_from_spec(config, q), str(event.text or ""))
            q.dp = DpState.CTX_BUILD
            q.ctx = ctx_on_user_input(q.ctx)
            return [RequestCtxAssembly(collect_id=event.user_turn_id)]

        if isinstance(event, CtxAssemblyComplete) and q.dp == DpState.CTX_BUILD:
            q.ctx = ctx_on_assembly_complete(q.ctx)
            st = self._state(q)
            st.ledger_mark = run.max_seq()
            # Read here, not when the turn starts: a refused param ends the turn with a plugin error, for a
            # user input and a steer alike. Without participants the turn ends at once (no params to check).
            if st.participants:
                st.params = self._params(config, st.participants)
            self._save(q, st)
            q.dp = DpState.EVALUATING
            return self.evaluate_next(q, run, config=config)

        if isinstance(event, EngineIoReturn) and q.dp == DpState.AWAITING_INGRESS:
            return apply_engine_io_return(q, run, event, config=config, evaluate=self.evaluate_next)

        return [NoOp()]

    def on_user_input(self, ctx: QProduct, event: object) -> DpState:
        return DpState.CTX_BUILD

    def on_steer(self, ctx: QProduct, event: object, *, config: KernelConfig) -> DpState:
        self._start(ctx, self._participants_from_spec(config, ctx), str(getattr(event, "context_text", "") or ""))
        return DpState.CTX_BUILD

    def on_context_complete(self, ctx: QProduct):
        return DpState.EVALUATING, None

    def on_evaluate(self, ctx: QProduct):
        return DpState.EVALUATING, None

    def evaluate_next(self, q: QProduct, run: RunLedger, *, config: KernelConfig) -> list[EgressSymbol]:
        """Load the turn state, advance it, store it back (a failed step is rolled back by the kernel)."""
        st = self._state(q)
        try:
            if not st.participants:
                return self._no_participants(q)
            return self._advance(st, q, run, config)
        finally:
            self._save(q, st)

    def _advance(self, st: _TurnState, q: QProduct, run: RunLedger, config: KernelConfig) -> list[EgressSymbol]:
        raise NotImplementedError

    # --- Participant resolution ---

    def _participants_from_spec(self, config: KernelConfig, q: QProduct | None = None) -> list[str]:
        """This agent's declared delegation targets (else its reachable peers), without the unavailable ones."""
        spec = config.agent_spec if isinstance(config.agent_spec, dict) else {}
        agent_id = str(config.agent_id or "").strip() or None
        away = unavailable_peers(spec) | unavailable_peers(q.running_spec if q is not None else None)
        targets = delegation_targets({"spec": spec}, agent_id=agent_id)
        if not targets:  # a topology writes its neighbours as peers that are not delegation targets: they count
            targets = reachable_peers({"spec": spec}, agent_id=agent_id)
        return [p for p in targets if p not in away]
