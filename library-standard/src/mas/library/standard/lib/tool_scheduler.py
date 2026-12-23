#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which slots a tool call shares: groups of tools, each with its own concurrency limit.

The slots themselves are the shared store of :mod:`mas.library.standard.lib.llm_scheduler` (one lock file for
every process on the host, calls served in arrival order). This module only says which bucket a tool uses.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mas.library.standard.lib.llm_scheduler import SchedulerPolicy, resolve_state_path

ALL_TOOLS = "*"


@dataclass(frozen=True)
class ToolGroup:
    """Tools that share ``max_concurrent`` slots (``per_tool``: each tool of the group has its own)."""

    name: str
    tools: tuple[str, ...]
    max_concurrent: int
    per_tool: bool = False

    def bucket(self, tool: str) -> str:
        return f"{self.name}/{tool}" if self.per_tool else self.name


@dataclass(frozen=True)
class ToolSchedulerPolicy:
    groups: tuple[ToolGroup, ...]
    state_path: Path
    warn_after_s: float = 300.0
    warn_every_s: float = 60.0
    queue_info_after_s: float = 60.0

    @classmethod
    def from_params(cls, params: dict[str, Any] | None) -> "ToolSchedulerPolicy":
        params = dict(params or {})
        raw_groups = params.get("groups")
        if not isinstance(raw_groups, dict) or not raw_groups:
            raise ValueError("tool_scheduler needs params.groups: {<name>: {tools: [...] | '*', max_concurrent: N}}")
        groups: list[ToolGroup] = []
        for name, body in raw_groups.items():
            if not isinstance(body, dict):
                raise ValueError(f"tool_scheduler group {name!r} must be a mapping")
            raw_tools = body.get("tools", ALL_TOOLS)
            tools = (
                (raw_tools.strip(),)
                if isinstance(raw_tools, str)
                else tuple(str(t).strip() for t in raw_tools or () if str(t).strip())
            )
            if not tools:
                raise ValueError(f"tool_scheduler group {name!r} lists no tools")
            limit = int(body.get("max_concurrent", 1))
            if limit < 1:
                raise ValueError(f"tool_scheduler group {name!r}: max_concurrent must be >= 1")
            groups.append(ToolGroup(str(name), tools, limit, per_tool=body.get("per_tool") is True))
        state = params.get("state_path") or params.get("state_dir")
        return cls(
            groups=tuple(groups),
            state_path=resolve_state_path(state) if state else resolve_state_path_default(),
            warn_after_s=max(0.0, float(params.get("warn_after_s", 300.0))),
            warn_every_s=max(0.01, float(params.get("warn_every_s", 60.0))),
            queue_info_after_s=max(0.0, float(params.get("queue_info_after_s", 60.0))),
        )

    def group_for(self, tool: str) -> ToolGroup | None:
        """The group naming *tool*, else the first ``"*"`` group, else ``None`` (the tool is not scheduled)."""
        for group in self.groups:
            if tool in group.tools:
                return group
        return next((group for group in self.groups if ALL_TOOLS in group.tools), None)

    def slots(self, group: ToolGroup) -> SchedulerPolicy:
        """The shared-store policy of *group*: a concurrency cap, no rate limit, no timeout."""
        return SchedulerPolicy(max_in_flight=group.max_concurrent, requests_per_minute=0.0, state_path=self.state_path)


def resolve_state_path_default() -> Path:
    from mas.runtime.xdg import mas_cache_root

    return (mas_cache_root() / "tool_scheduler.json").resolve()
