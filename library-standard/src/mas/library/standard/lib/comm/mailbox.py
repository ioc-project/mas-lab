#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Serialize concurrent user turns onto one session queue.

The A2A listener maps ``contextId`` to ``session_id`` (the stack path maps it to the context id: see
``docs/references/ids.md``) and ``message/send`` to
:meth:`SessionTurnMailbox.submit` (queue a turn at the tail). Two
connections without a context id are two sessions. Two connections that
reuse the same context id share this mailbox: enqueue is concurrent;
draining a turn is exclusive. This path never amends an in-flight
decode — that is control-protocol ``steer``.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import Future
from typing import Any, Callable

from mas.library.standard.lib.comm.headers import _bound_validated, merge_headers
from mas.library.standard.lib.comm.message import bound_envelope
from mas.library.standard.lib.comm.turn_queue import TurnInputQueue
from mas.runtime.contracts.receive_api import Envelope


class SessionTurnMailbox:
    """One FIFO per session. Callers wait for *their* queued item to run."""

    def __init__(self, queue: TurnInputQueue | None = None) -> None:
        self.queue = queue or TurnInputQueue()
        self._locks: dict[tuple[str, str], threading.RLock] = {}
        self._meta = threading.Lock()
        self._results: dict[str, Future[Any]] = {}
        self._item_runs: dict[str, Callable[[str], Any]] = {}

    def resolve_session_id(self, session_id: str | None) -> str:
        return str(session_id or "") or str(uuid.uuid4())

    @staticmethod
    def slot(agent_id: str, context_id: str = "") -> str:
        """The queue and lock name of an agent in a context: the agent's own in its default context."""
        return f"{agent_id}\x1f{context_id}" if context_id else str(agent_id or "")

    def lock(self, session_id: str, agent_id: str = "", context_id: str = "") -> threading.RLock:
        key = (self.slot(agent_id, context_id), str(session_id))
        with self._meta:
            return self._locks.setdefault(key, threading.RLock())

    def submit(
        self,
        session_id: str,
        text: str,
        *,
        source: str = "a2a",
        run: Callable[[str], Any],
        actor: str = "",
        agent_id: str = "",
        envelope: Envelope | None = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        slot_context: str = "",
    ) -> Any:
        """A2A Send Message: enqueue a turn at the tail, then drain until it runs.

        Never calls ``steer`` / ``request_preempt``. Additional messages on a
        working task wait their turn. ``input-required`` is HITL, not this
        path. ``agent_id`` selects that agent's inbox in this session; empty
        is the session's own user-turn queue.
        """
        slot = self.slot(agent_id, slot_context)
        input_id = self.queue.enqueue(
            session_id,
            text,
            source=source,
            actor=actor,
            action="turn",
            at="tail",
            agent_id=slot,
            envelope=envelope,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
        )
        future: Future[Any] = Future()
        with self._meta:
            self._results[input_id] = future
            self._item_runs[input_id] = run
        with self.lock(session_id, agent_id, slot_context):
            while not future.done():
                item = self.queue.pop(session_id, agent_id=slot)
                if item is None:
                    break
                pending = self._results.get(item.input_id)
                fn = self._item_runs.get(item.input_id, run)
                try:
                    if item.envelope is not None:
                        with (
                            bound_envelope(item.envelope),
                            _bound_validated(merge_headers(dict(item.envelope.headers))),
                        ):
                            result = fn(item.text)
                    else:
                        result = fn(item.text)
                    if pending is not None and not pending.done():
                        pending.set_result(result)
                except Exception as exc:
                    if pending is not None and not pending.done():
                        pending.set_exception(exc)
                    elif pending is None:
                        raise
        with self._meta:
            self._results.pop(input_id, None)
            self._item_runs.pop(input_id, None)
        return future.result()
