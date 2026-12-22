#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Design-pattern plugins: a pattern decides, the kernel carries the decision out (``DesignPatternPlugin``).

Patterns (ReAct, CoT, SinglePass, …) register with the kernel; the kernel never
imports pattern-specific logic. See runtime/docs/design-patterns.md.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Protocol

from mas.runtime.machines.design_pattern.decision import Decision, Turn
from mas.runtime.schema.egress import EgressSymbol


class KernelConfigProtocol(Protocol):
    pattern_plugin_id: str
    gov_trigger_destructive: bool
    hitl_on_tool: bool
    enable_memory_egress: bool
    enable_transport_egress: bool


class MealyPlugin(Protocol):
    """What the kernel asks of every design-pattern plugin: the new data and the decision, from the turn it is shown."""

    plugin_id: str

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]: ...


class DesignPatternPlugin(ABC):
    """Base class for in-process pattern plugins.

    A pattern implements :meth:`decide` (and, when its data needs it, :meth:`start` and :meth:`steer`): functions of
    values that return new values. The kernel carries the decision out (``kernel/pattern.py``); a pattern never touches
    the kernel state.
    """

    plugin_id: str
    STEER_MODES: frozenset[str] = frozenset({"after", "preempt", "replace"})
    #: The pattern arms timers (asks for ``timer_set`` / ``timer_cancel``). ``False`` declares it arms none; the
    #: conformance kit then checks that it asks for none, and runs the timer checks on a pattern that declares ``True``.
    ARMS_TIMERS: bool = False
    #: The pattern asks for tool calls (a call a human may hold, that an abort may interrupt). ``False`` declares it
    #: asks for none (it makes one model call and answers); the conformance kit then does not run the checks on tool
    #: calls.
    SENDS_TOOL_CALLS: bool = True
    #: The reference schedule the pattern follows after a model reply (``react``, ``single_pass`` or ``cot``), or
    #: ``None``: it follows none of them.
    TRACE_MODEL: str | None = None
    #: The most model calls one turn may make when the model always asks for another round, or ``None``: it declares no
    #: round bound of its own.
    ROUND_BOUND: int | None = None
    #: The event of ``peers.yaml`` the kernel applies when the pattern has evaluated a reply and decided (what the
    #: telemetry shows as at rest between two calls), or ``None``: none. The pattern names it; it never moves a peer.
    EVALUATED: str | None = None

    # --- what a pattern implements ---

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        """The data of the pattern when a turn starts (a user input at rest). The default keeps it as it is."""
        return turn.data

    @abstractmethod
    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        """The new data of the pattern and what to do next, from the ledger. A pure function of ``turn``."""

    def steer(self, turn: Turn, event: object) -> Mapping[str, Any]:
        """The data of the pattern after an operator steer (the context is collected again). The default keeps it."""
        return turn.data

    def sent(self, data: Mapping[str, Any], receipt: tuple) -> Mapping[str, Any]:
        """The kernel sent the batch of calls this pattern decided (``CallTools``): ``receipt`` is the id of each call
        that left (``(None,)`` for a batch of one), fewer when governance or a human stopped it.
        Returns the new data."""
        return data

    def ignored(self) -> list[EgressSymbol]:
        """What an event the pattern has no use for in its state answers (nothing, by default)."""
        return []

    def validate_params(self, config: KernelConfigProtocol) -> None:  # noqa: B027
        """Refuse params the pattern cannot run with. The kernel calls it when it is configured, before any message.

        Raise ``ValueError`` with the reason. The default accepts everything.
        """
