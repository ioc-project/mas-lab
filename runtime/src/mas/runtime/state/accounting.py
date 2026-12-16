#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kernel-owned call accounting. The runtime counts; plugins decide."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.state.fields import PluginState, state_field

ACCOUNTING_MAP = "accounting"

_logger = logging.getLogger(__name__)
_warned_unpriced = False

# A call can only be judged again while it is the one the kernel is working on (a human approval,
# a retry). The ids of a turn are all kept until the next turn starts, so a batch of any size is
# counted once; then only the most recent ones stay.
SEEN_WINDOW = 256


@dataclass
class Accounting(PluginState):
    """Admitted egress counts, once per (operation, correlation id).

    ``calls`` is cumulative: a backtrack does not give real calls back. ``seen`` is not: it goes
    back with the kernel, which reuses the correlation ids of the abandoned branch, so a call
    executed again is counted again: whatever rewinds the id allocator calls ``rewind`` with the
    new high id. It is pruned to the latest ids when a turn starts, never during one.
    """

    calls: dict[tuple[str, str], int] = state_field(default_factory=dict, cumulative=True)
    seen: set[tuple[str, int]] = state_field(default_factory=set)
    # What the model calls used, per agent: ``prompt_tokens``, ``completion_tokens``, ``total_tokens``,
    # ``cost_usd`` (calls with a known price only) and ``unpriced_calls`` (calls that reported usage
    # but had no price). Cumulative like ``calls``: tokens spent are not given back by a backtrack.
    usage: dict[tuple[str, str], float] = state_field(default_factory=dict, cumulative=True)

    def used(self, key: str, *, agent: str | None = None) -> float:
        """One usage quantity for one agent, or the sum over agents when *agent* is omitted."""
        if agent is not None:
            return float(self.usage.get((agent, key), 0))
        return sum(float(n) for (_, name), n in self.usage.items() if name == key)

    def record_usage(self, usage: object, pricing: object, *, agent: str, cid: int | None = None) -> None:
        """Add the usage a model call reported. A call that reported none adds nothing.

        With a kernel *cid*, a call is added once: the same result committed again adds nothing. A model call
        has no price unless the engine supplied ``pricing``; the first such call is logged as a warning, since a
        ``max_cost_usd`` limit cannot be checked against calls without a price.
        """
        if not isinstance(usage, dict) or not usage:
            return
        if cid is not None and cid > 0 and ("USAGE", cid) in self.seen:
            return

        def whole(name: str) -> int | None:
            raw = usage.get(name)  # type: ignore[union-attr]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
                return None
            return int(raw)

        prompt, completion, total = whole("prompt_tokens"), whole("completion_tokens"), whole("total_tokens")
        if total is None and (prompt is not None or completion is not None):
            total = (prompt or 0) + (completion or 0)
        if total is None:
            return
        if cid is not None and cid > 0:
            self.seen.add(("USAGE", cid))
        for key, value in (("prompt_tokens", prompt), ("completion_tokens", completion), ("total_tokens", total)):
            if value:
                self.usage[(agent, key)] = float(self.usage.get((agent, key), 0)) + value
        from mas.runtime.engine.llm_output_limits import estimate_model_cost_usd

        cost = estimate_model_cost_usd("", usage, pricing_override=pricing if isinstance(pricing, dict) else None)
        if cost is None:
            global _warned_unpriced
            if not _warned_unpriced:
                _warned_unpriced = True
                _logger.warning(
                    "a model call reported usage but has no known price: its cost is not counted, and a "
                    "max_cost_usd limit cannot be checked (set the model pricing)"
                )
        key = "unpriced_calls" if cost is None else "cost_usd"
        self.usage[(agent, key)] = float(self.usage.get((agent, key), 0)) + (1 if cost is None else cost)

    def count(self, op: str, *, agent: str | None = None) -> int:
        """Count for one agent, or the sum over agents when *agent* is omitted."""
        if agent is not None:
            return int(self.calls.get((agent, op), 0))
        return sum(n for (who, operation), n in self.calls.items() if operation == op)

    def record(self, op: str, *, agent: str, cid: int | None = None) -> bool:
        """Count this egress once per kernel correlation id; with no id, or one that is not the kernel's, always.

        Kernel ids start at 1. A boundary that judges calls of its own (an agent loop) numbers them below 1, so
        its ids never meet the kernel's. Returns True when counted.
        """
        if cid is not None and cid > 0:
            key = (op, cid)
            if key in self.seen:
                return False
            self.seen.add(key)
        slot = (agent, op)
        self.calls[slot] = int(self.calls.get(slot, 0)) + 1
        return True

    def rewind(self, high: int) -> None:
        """The id allocator went back to *high*: ids above it will be handed out again, so they are not counted yet."""
        self.seen.difference_update({entry for entry in self.seen if entry[1] > high})

    def start_turn(self) -> None:
        """Keep only the latest ids. Nothing is in flight between turns."""
        if len(self.seen) > SEEN_WINDOW:
            floor = max(cid for _, cid in self.seen) - SEEN_WINDOW
            self.seen.difference_update({entry for entry in self.seen if entry[1] <= floor})


def _accounting_of(config: object) -> Accounting | None:
    from mas.runtime.kernel.config import KernelConfig

    if not isinstance(config, KernelConfig) or not config.state.has(ACCOUNTING_MAP):
        return None
    owned = config.state.owned(ACCOUNTING_MAP)
    return owned if isinstance(owned, Accounting) else None


def rewind_accounting(config: object, high: int) -> None:
    """Make the accounting consistent with an id allocator that went back to *high*."""
    accounting = _accounting_of(config)
    if accounting is not None:
        accounting.rewind(high)


def start_turn_accounting(config: object) -> None:
    accounting = _accounting_of(config)
    if accounting is not None:
        accounting.start_turn()


def record_admitted(intent: EgressIntentView, config: object) -> None:
    """Count an admitted egress on the session accounting map."""
    record_call(config, intent.op, cid=intent.correlation_id)


def record_call(config: object, op: str, *, cid: int | None = None) -> None:
    """Count one call. An engine-internal call has no correlation id and is always counted."""
    accounting = _accounting_of(config)
    if accounting is not None:
        accounting.record(op, agent=config.agent_id, cid=cid)  # type: ignore[attr-defined]


def record_usage(config: object, usage: object, pricing: object = None, *, cid: int | None = None) -> None:
    """Add what one model call reported (tokens, and cost where the engine knew a price)."""
    accounting = _accounting_of(config)
    if accounting is not None:
        accounting.record_usage(usage, pricing, agent=config.agent_id, cid=cid)  # type: ignore[attr-defined]


def ensure_accounting(registry: object) -> Accounting:
    """Declare the kernel accounting map when a registry does not already have it."""
    from mas.runtime.state.registry import KERNEL_KIND, StateRegistry

    if not isinstance(registry, StateRegistry):
        raise TypeError("ensure_accounting requires a StateRegistry")
    if not registry.has(ACCOUNTING_MAP):
        registry.declare(ACCOUNTING_MAP, Accounting(), owner="kernel", kind=KERNEL_KIND)
    owned = registry.owned(ACCOUNTING_MAP)
    if not isinstance(owned, Accounting):
        raise TypeError("map 'accounting' must be an Accounting instance")
    return owned
