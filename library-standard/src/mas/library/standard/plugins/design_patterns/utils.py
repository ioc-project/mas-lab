#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared utility functions for deterministic design patterns."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.egress_gate import schedule_tool_egress
from mas.runtime.kernel.parallel_tools import schedule_parallel_tools_egress
from mas.runtime.kernel.state import QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol
from mas.runtime.schema.ingress import ToolCallSpec

if TYPE_CHECKING:
    from .base import _DeterministicBase


def dispatch_single(
    pattern: _DeterministicBase,
    q: QProduct,
    run: RunLedger,
    config: KernelConfig,
    task: str,
    participant: str,
) -> list[EgressSymbol]:
    """Dispatch task to a single agent."""
    q.pending_tool_name = pattern._delegate_tool_name(participant)
    q.pending_tool_args = {"task": task}
    return schedule_tool_egress(q, run, config)


def dispatch_parallel(
    pattern: _DeterministicBase,
    q: QProduct,
    run: RunLedger,
    config: KernelConfig,
    tasks: dict[str, str],
) -> list[EgressSymbol]:
    """Send each agent of ``tasks`` its own task, in one batch (in the mapping's order)."""
    specs = [
        ToolCallSpec(tool_name=pattern._delegate_tool_name(agent), tool_arguments={"task": task})
        for agent, task in tasks.items()
    ]
    return schedule_parallel_tools_egress(q, run, config, specs)


def normalize_answer(text: str) -> str:
    """What a vote compares: the text case-folded, with every run of whitespace made one space, trimmed."""
    return " ".join(text.casefold().split())


def majority_vote(answers: list[str]) -> str | None:
    """The answer most answers agree with after :func:`normalize_answer`; ``None`` when there is none.

    A tie goes to the answer seen first. The winner is returned as its first occurrence was written.
    """
    counts: dict[str, int] = {}
    first: dict[str, str] = {}
    for answer in answers:
        key = normalize_answer(answer)
        counts[key] = counts.get(key, 0) + 1
        first.setdefault(key, answer)
    if not counts:
        return None
    best = max(counts.values())
    winner = next(key for key in counts if counts[key] == best)  # dicts keep first-seen order
    return first[winner]
