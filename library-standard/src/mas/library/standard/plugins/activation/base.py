#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared options of an activation plugin: limit, overflow, merge, window, when_busy."""

from __future__ import annotations

from collections.abc import Sequence

from mas.runtime.boundary.activation import Admit, AgentView, Envelope, InboxView

WHEN_BUSY = frozenset({"queue", "busy", "inject", "drop"})
OVERFLOW = frozenset({"reject", "drop_oldest", "drop_newest"})
MERGE = frozenset({"concat", "per_message", "latest"})


class ActivationBase:
    """Default hooks. Subclasses set ``plugin_id`` and override ``activate``."""

    plugin_id = ""
    wakes_on_enqueue = False
    when_busy_default = "queue"
    when_busy_allowed = WHEN_BUSY

    def __init__(
        self,
        *,
        limit: int = 64,
        overflow: str = "reject",
        merge: str = "concat",
        batch_window_s: float = 0,
        when_busy: str | None = None,
        **_ignored: object,
    ) -> None:
        self.limit = int(limit)
        self.overflow = overflow if overflow in OVERFLOW else "reject"
        self.merge = merge if merge in MERGE else "concat"
        self.batch_window_s = float(batch_window_s or 0)
        allowed = type(self).when_busy_allowed
        default = type(self).when_busy_default
        chosen = default if when_busy is None or when_busy == "" else str(when_busy)
        if chosen not in allowed:
            raise ValueError(f"when_busy {chosen!r} is not valid for {type(self).plugin_id or type(self).__name__}")
        self.when_busy = chosen

    def waits(self, env: Envelope, *, busy: bool) -> bool:
        """Call-and-return waits for a task or ask. Subclasses add idle inform."""
        del busy
        return env.intent in {"", "task", "ask"}

    def admit(self, env: Envelope, view: InboxView) -> Admit:
        del env, view
        return "accept"

    def activate(self, view: InboxView, agent: AgentView) -> bool:
        del view, agent
        return False

    def take(self, view: InboxView) -> Sequence[Envelope]:
        pending = view.pending
        if not pending:
            return ()
        if self.merge == "latest":
            return pending[-1:]
        if self.merge == "per_message":
            return pending[:1]
        if self.batch_window_s > 0:
            first = pending[0].sent_at
            return tuple(item for item in pending if item.sent_at - first <= self.batch_window_s)
        return pending

    def render(self, batch: Sequence[Envelope]) -> str:
        return "\n".join(_line(item) for item in batch)


def _line(env: Envelope) -> str:
    extras = [f"{key}={env.fields[key]}" for key in env.fields if str(key).startswith("x.")]
    body = str(env.body or "")
    head = f"[from {env.sender} in {env.channel or '-'}, id {env.id}]"
    if extras:
        return f"{head} {' '.join(extras)}\n{body}"
    return f"{head}\n{body}" if env.channel else body
