#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Design-pattern plugins — implement M_dp Mealy protocol (DesignPatternPlugin).

Patterns (ReAct, CoT, SinglePass, …) register with the kernel; the kernel never
imports pattern-specific logic. See runtime/docs/design-patterns.md.
"""

from __future__ import annotations

import logging
from abc import ABC
from collections.abc import Mapping
from typing import Any, Protocol

from mas.runtime.kernel.state import DpState, QProduct, RunLedger
from mas.runtime.machines.design_pattern.decision import Decision, Turn
from mas.runtime.schema.egress import EgressSymbol
from mas.runtime.schema.governance import GovPolicyProfile
from mas.runtime.schema.ingress import IngressSymbol

ContextView = QProduct
logger = logging.getLogger(__name__)


class KernelConfigProtocol(Protocol):
    pattern_plugin_id: str
    gov_policy_profile: GovPolicyProfile
    gov_block_destructive: bool
    gov_trigger_destructive: bool
    hitl_on_tool: bool
    enable_memory_egress: bool
    enable_transport_egress: bool


class MealyPlugin(Protocol):
    """What the kernel asks of every design-pattern plugin."""

    plugin_id: str

    def handle_event(
        self,
        ctx: ContextView,
        run: RunLedger,
        event: IngressSymbol,
        *,
        config: KernelConfigProtocol,
    ) -> list[EgressSymbol]: ...

    def on_steer(self, ctx: ContextView, event: object, *, config: KernelConfigProtocol) -> DpState: ...

    def evaluate_next(
        self,
        ctx: ContextView,
        run: RunLedger,
        *,
        config: KernelConfigProtocol,
    ) -> list[EgressSymbol]:
        """Drive the next evaluation step (the kernel calls this on its hot loop)."""
        ...


_WARNED_V1: set[type] = set()


def warn_if_first_api(plugin: object) -> bool:
    """Say once per class that a pattern which moves the state itself (``handle_event``) is the first plugin API.

    That API is deprecated for one release: the kernel still asks such a pattern through its three methods, and the
    pattern keeps its own rollback. Returns whether the plugin is of the first API.
    """
    cls = type(plugin)
    if not uses_first_api(cls):
        return False
    if cls not in _WARNED_V1:
        _WARNED_V1.add(cls)
        logger.warning(
            "%s moves the kernel state itself (handle_event): that design-pattern API is deprecated and goes in the "
            "next release; implement decide(turn) -> (data, decision) instead (see runtime/docs/design-patterns.md)",
            cls.__name__,
        )
    return True


def uses_first_api(cls: type) -> bool:
    """A pattern class that overrides ``handle_event`` (and so moves the state itself) and does not decide."""
    return (
        getattr(cls, "handle_event", None) is not DesignPatternPlugin.handle_event
        and getattr(cls, "decide", None) is DesignPatternPlugin.decide
    )


class DesignPatternPlugin(ABC):
    """Base class for in-process pattern plugins.

    A pattern implements :meth:`decide` (and, when its data needs it, :meth:`start` and :meth:`steer`): functions of
    values that return new values. The kernel carries the decision out. ``handle_event``, ``on_steer`` and
    ``evaluate_next`` are what the kernel calls; here they ask ``decide``. A pattern of the first API overrides them.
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
    #: The kernel asks the pattern for its first move through ``evaluate_next`` too, not only after a return (the
    #: recorded behaviour of the deterministic family, which the kernel cassettes keep).
    ASKED_BY_EVALUATE: bool = False

    # --- what a pattern implements ---

    def start(self, turn: Turn, event: object) -> Mapping[str, Any]:
        """The data of the pattern when a turn starts (a user input at rest). The default keeps it as it is."""
        return turn.data

    def decide(self, turn: Turn) -> tuple[Mapping[str, Any], Decision]:
        """The new data of the pattern and what to do next, from the ledger. A pure function of ``turn``."""
        raise NotImplementedError(f"{type(self).__name__} implements neither decide nor handle_event")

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

    # --- what the kernel calls ---

    def handle_event(
        self,
        ctx: ContextView,
        run: RunLedger,
        event: IngressSymbol,
        *,
        config: KernelConfigProtocol,
    ) -> list[EgressSymbol]:
        """Apply one ingress symbol: ask :meth:`decide`, carry the decision out (``kernel/pattern.py``)."""
        from mas.runtime.kernel import pattern

        return pattern.handle(self, ctx, run, event, config)  # type: ignore[arg-type]

    def on_steer(
        self,
        ctx: ContextView,
        event: object,
        *,
        config: KernelConfigProtocol,
    ) -> DpState:
        """An operator steer: the data :meth:`steer` gives; the context is collected again."""
        if uses_first_api(type(self)):
            return DpState.CTX_BUILD
        from mas.runtime.kernel import pattern

        return pattern.steer(self, ctx, event, config)  # type: ignore[arg-type]

    def evaluate_next(
        self,
        ctx: ContextView,
        run: RunLedger,
        *,
        config: KernelConfigProtocol,
        cause: str = "return",
    ) -> list[EgressSymbol]:
        if uses_first_api(type(self)):
            return []
        from mas.runtime.kernel import pattern

        return pattern.evaluate(self, ctx, run, config, cause=cause)  # type: ignore[arg-type]
