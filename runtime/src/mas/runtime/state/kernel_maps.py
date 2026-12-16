#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Standard kernel maps: ``usage`` (what each agent has used) and ``roster`` (who is in the session).

Both are read-only to plugins. ``usage`` is a projection of ``accounting``: the kernel counts a call or a token
once, there, and this map only reads it back per agent. ``roster`` is written by the session when it builds its
agents.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting, ensure_accounting
from mas.runtime.state.fields import PluginState, state_field
from mas.runtime.state.permits import PERMITS_MAP

USAGE_MAP = "usage"
ROSTER_MAP = "roster"

# Every map the kernel owns: a plugin card may read these, never publish them.
KERNEL_MAPS: frozenset[str] = frozenset({ACCOUNTING_MAP, PERMITS_MAP, USAGE_MAP, ROSTER_MAP})


@dataclass
class AgentUsage:
    llm_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class Usage(PluginState):
    """Per-agent LLM calls, tool calls and provider tokens, rebuilt from ``accounting`` on every read.

    Nothing writes here: ``accounting`` is the one counter, and it is what a checkpoint restores. The copy
    in a checkpoint is a convenience for readers of the file.
    """

    agents: dict[str, AgentUsage] = state_field(default_factory=dict)
    source: Accounting | None = field(default=None, repr=False, compare=False)

    def refresh(self) -> None:
        source = self.source
        if source is None:
            return
        rows: dict[str, AgentUsage] = {}
        for (agent, op), n in list(source.calls.items()):
            attr = {"LLM_CALL": "llm_calls", "TOOL_CALL": "tool_calls"}.get(op)
            if attr:
                setattr(rows.setdefault(agent, AgentUsage()), attr, int(n))
        for (agent, kind), n in list(source.usage.items()):
            attr = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens"}.get(kind)
            if attr:
                setattr(rows.setdefault(agent, AgentUsage()), attr, int(n))
        self.agents = rows

    before_snapshot = refresh


@dataclass
class RosterRow:
    role: str = ""
    model: str = ""


@dataclass
class Roster(PluginState):
    """The agents of the session by id, with the role the MAS gives them and the model each runs."""

    agents: dict[str, RosterRow] = state_field(default_factory=dict)

    def fill(self, rows: Mapping[str, tuple[str, str]]) -> None:
        """Replace the roster: agent id -> (role, model). Called once, when the session has built its agents."""
        self.agents = {agent: RosterRow(role=role, model=model) for agent, (role, model) in rows.items()}


def ensure_kernel_maps(registry: object) -> None:
    """Declare ``usage`` and ``roster`` (and the ``accounting`` they read) when a registry lacks them."""
    from mas.runtime.state.registry import KERNEL_KIND, StateRegistry

    if not isinstance(registry, StateRegistry):
        raise TypeError("ensure_kernel_maps requires a StateRegistry")
    accounting = ensure_accounting(registry)
    if not registry.has(USAGE_MAP):
        registry.declare(USAGE_MAP, Usage(source=accounting), owner="kernel", kind=KERNEL_KIND)
    if not registry.has(ROSTER_MAP):
        registry.declare(ROSTER_MAP, Roster(), owner="kernel", kind=KERNEL_KIND)


def fill_roster(registry: object, rows: Mapping[str, tuple[str, str]]) -> None:
    """Write the session roster into *registry* (the session, which built the agents, is the only writer)."""
    from mas.runtime.state.registry import StateRegistry

    if not isinstance(registry, StateRegistry) or not registry.has(ROSTER_MAP):
        raise TypeError("fill_roster requires a StateRegistry with a roster map")
    owned = registry.owned(ROSTER_MAP)
    if not isinstance(owned, Roster):
        raise TypeError("map 'roster' must be a Roster instance")
    owned.fill(rows)
