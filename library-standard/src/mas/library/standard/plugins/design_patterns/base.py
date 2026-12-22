#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Base class for deterministic design-pattern plugins.

The turn state of a pattern (who takes part, the task, how far the turn got, its params) is plain data in
``q.dp_data``, not on the plugin: a checkpoint carries it, a kernel restored with a new plugin instance continues
the turn, and a step the kernel does not commit leaves it as it was, because :meth:`_DeterministicBase.decide` works
on a copy and returns the new data.

A pattern reads the replies of its delegates by agent (:meth:`_DeterministicBase._replies`), each with the
outcome the kernel recorded: an answer, a failure (the call ran and failed) or a refusal (the call did not run).
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import string
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

from mas.library.standard.lib.comm.delegation_policy import delegation_targets
from mas.runtime.contracts.delegation import (
    delegate_tool_name,
    parse_delegate_tool_name,
    reachable_peers,
    unavailable_peers,
)
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.state import ResultOutcome, RunLedger
from mas.runtime.machines.design_pattern.decision import Answer, Decision, Turn
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EgressSymbol, EmitClientResponse, NoOp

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

    def _state(self, data: Mapping[str, Any]) -> _TurnState:
        """The turn state stored in ``data``, as a copy of its own: changing it changes nothing until it is saved."""
        stored = data.get(self._state_key())
        return self.State(**copy.deepcopy(stored)) if isinstance(stored, dict) else self.State()

    def _save(self, data: dict[str, Any], st: _TurnState) -> None:
        data[self._state_key()] = asdict(st)

    def _start(
        self, data: dict[str, Any], participants: list[str], task: str, params: dict[str, Any] | None = None
    ) -> _TurnState:
        """A fresh turn state in ``data``."""
        st = self.State(participants=list(participants), original_task=task, params=dict(params or {}))
        self._save(data, st)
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

    def _no_participants(self) -> Decision:
        """The answer when no participants are configured: an early end."""
        logger.warning(
            "%s has no participants: this agent declares no available peers (spec.communication.peers).",
            self.plugin_id,
        )
        return self._finish("Deterministic run complete (no participants).")

    @staticmethod
    def _finish(txt: str) -> Decision:
        """The turn is complete: the final response to the client."""
        return Answer(EmitClientResponse(content=txt, finish_reason="stop"))

    # --- The design pattern API (identical for all deterministic patterns) ---

    def ignored(self) -> list[EgressSymbol]:
        return [NoOp()]

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return self._restart(turn, str(getattr(event, "text", "") or ""))

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        return self._restart(turn, str(getattr(event, "context_text", "") or ""))

    def _restart(self, turn: Turn, task: str) -> dict[str, Any]:
        data = dict(turn.data)
        self._start(data, self._participants_from_spec(turn.config, turn.running_spec), task)
        return data

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        """Load the turn state, advance it, store it back; ``data`` is a copy, so the turn data is never changed."""
        data = dict(turn.data)
        if turn.cause == "context":
            st = self._state(data)
            st.ledger_mark = turn.run.max_seq()
            # Read here, not when the turn starts: a refused param ends the turn with a plugin error, for a
            # user input and a steer alike. Without participants the turn ends at once (no params to check).
            if st.participants:
                st.params = self._params(turn.config, st.participants)
            self._save(data, st)
        return data, self._evaluate(data, dataclasses.replace(turn, data=data))

    def _evaluate(self, data: dict[str, Any], turn: Turn) -> Decision:
        """The next move of the turn whose state is in ``data`` (changed in place: the caller owns it)."""
        st = self._state(data)
        try:
            if not st.participants:
                return self._no_participants()
            return self._advance_turn(st, data, turn)
        finally:
            self._save(data, st)

    def _advance_turn(self, st: _TurnState, data: dict, turn: Turn) -> Decision:
        return self._advance(st, data, turn.run, turn.config)

    def _advance(self, st: _TurnState, data: dict, run: RunLedger, config: KernelConfig) -> Decision:
        raise NotImplementedError

    # --- Participant resolution ---

    def _participants_from_spec(self, config: KernelConfig, running_spec: dict | None = None) -> list[str]:
        """This agent's declared delegation targets (else its reachable peers), without the unavailable ones."""
        spec = config.agent_spec if isinstance(config.agent_spec, dict) else {}
        agent_id = str(config.agent_id or "").strip() or None
        away = unavailable_peers(spec) | unavailable_peers(running_spec)
        targets = delegation_targets({"spec": spec}, agent_id=agent_id)
        if not targets:  # a topology writes its neighbours as peers that are not delegation targets: they count
            targets = reachable_peers({"spec": spec}, agent_id=agent_id)
        return [p for p in targets if p not in away]
