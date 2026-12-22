#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Base of the receive API plugins: the options (limit, overflow, merge, window, when_busy) and the default decision."""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from mas.library.standard.lib.comm.turn_queue import QueueAt
from mas.runtime.contracts.receive_api import Admit, AgentView, Decision, Envelope, InboxView

WHEN_BUSY = frozenset({"queue", "busy", "inject", "drop"})
WHEN_WAITING = frozenset({"decline", "queue"})
OVERFLOW = frozenset({"reject", "drop_oldest", "drop_newest"})
MERGE = frozenset({"concat", "per_message", "latest"})


class ReceiveBase:
    """Default hooks. Subclasses set ``plugin_id`` and override ``activate``."""

    plugin_id = ""
    #: The inbox APIs it uses: ``inbox.enqueue`` (it queues a message), ``inbox.wake`` (it starts a turn on a queued
    #: message) and ``inbox.refuse`` (it can decline or drop a message: admit, busy, a call into a waiting turn).
    USES: ClassVar[frozenset[str]] = frozenset({"inbox.enqueue", "inbox.refuse"})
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
        when_waiting: str = "decline",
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
        if when_waiting not in WHEN_WAITING:
            raise ValueError(f"when_waiting {when_waiting!r} is not one of {sorted(WHEN_WAITING)}")
        self.when_waiting = when_waiting  # a call to an agent that waits for a call of its own: decline, or queue

    def decide(self, env: Envelope, view: InboxView, agent: AgentView) -> Decision:
        """The default decision, from the small hooks below. Override it to choose any action of the closed set.

        ``admit`` can drop or refuse; a message nobody waits for is queued at ``place``; one a caller waits for
        starts a turn, or, when the agent is busy, follows ``when_busy`` (queue behind the turn, decline as busy,
        drop, or steer the running turn).
        """
        verdict = self.admit(env, view)
        if verdict == "drop":
            return Decision("drop")
        if verdict == "refuse":
            return Decision("decline", reason="receive API refused the message")
        busy = agent.status == "running"
        if agent.waiting and env.intent in {"", "task", "ask"} and self.when_waiting == "decline":
            # a call into the context whose turn waits for a call of its own: neither could ever answer
            return Decision(
                "decline",
                reason=f"busy waiting: {env.recipient} waits for the answer of a call it sent in this context, "
                f"so it cannot take the call of {env.sender} in it",
            )
        if not self.waits(env, busy=busy):
            return Decision("queue", at=self.place(env, view))
        if busy and self.when_busy == "busy":
            return Decision("decline", reason="busy")
        if busy and self.when_busy == "drop":
            return Decision("drop")
        if busy and self.when_busy == "inject":
            return Decision("steer")
        return Decision("start")

    def waits(self, env: Envelope, *, busy: bool) -> bool:
        """Call-and-return waits for a task or ask. Subclasses add idle inform."""
        del busy
        return env.intent in {"", "task", "ask"}

    def place(self, env: Envelope, view: InboxView) -> QueueAt:
        """Where a message that waits goes in the queue: ``tail`` (the default), ``head`` or an index."""
        del env, view
        return "tail"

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
