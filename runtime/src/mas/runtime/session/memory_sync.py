#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Carry the cross-turn conversation buffer of an agent between its context host and a :class:`ConversationMemory`.

``spec.working_memory.persistent`` (default true) says whether an agent keeps it. A turn starts by taking the buffer
saved for its ``(memory_key, agent_id)`` and ends by saving it; the same instance and host serve every turn, so a
bucket with nothing saved starts empty rather than inheriting what another bucket left in the host. The state moves as
a value through ``export_state`` / ``import_state`` / ``clear_state``: nothing here knows what is inside.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.contracts.context_host import ConversationMemory


def is_persistent(instance: Any) -> bool:
    """``instance.working_memory.persistent``: one check for the delegation dispatch and a directly driven session."""
    return bool(getattr(getattr(instance, "working_memory", None), "persistent", True))


def sync_working_memory_in(instance: Any, *, memory_key: str, agent_id: str, registry: ConversationMemory) -> None:
    """Before a turn: restore this agent's buffer, or clear it when it keeps none (no system prompt is touched)."""
    ctx = getattr(instance.driver, "ctx", None)
    if ctx is None:
        return
    snapshot = registry.get(memory_key, agent_id) if is_persistent(instance) else None
    if snapshot is None:
        ctx.clear_state()
    else:
        ctx.import_state(snapshot)


def sync_working_memory_out(instance: Any, *, memory_key: str, agent_id: str, registry: ConversationMemory) -> None:
    """After a turn: save this agent's buffer for next time."""
    if not is_persistent(instance):
        return
    ctx = getattr(instance.driver, "ctx", None)
    if ctx is None:
        return
    registry.put(memory_key, agent_id, ctx.export_state())
