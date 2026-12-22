#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One turn at a time for an agent, whichever thread or loop asks.

The guard is a plain lock taken without blocking a loop: ``async with guard.ahold()`` waits in a worker
thread, ``with guard.hold()`` waits in the caller's thread. It is re-entrant along one call chain (the
holder is remembered in a context variable), so an agent that delegates and is delegated back to by its
own call does not wait for itself. Anyone else waits up to ``wait_s`` and then gets an error.

The lock and the context variable are the interpreter's, so the guard mirrors them in the ``turn_guard`` table: it
steps the table where the lock changes hands and a step the table refuses is a guard that lost track of its lock.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.machines import spec

_TABLE = spec.load("turn_guard")

_HELD: contextvars.ContextVar[frozenset[int]] = contextvars.ContextVar("mas_turn_guards_held", default=frozenset())


class TurnGuard:
    def __init__(self, agent_id: str = "", wait_s: float | None = None) -> None:
        self.agent_id = agent_id
        self.wait_s = None if wait_s is None else float(wait_s)  # None: wait without limit
        self._lock = threading.Lock()
        self._state = _TABLE.initial()
        self._steps = threading.Lock()  # the table's state is stepped by whichever thread changes the lock's hands

    def _step(self, event: str) -> str:
        with self._steps:
            self._state, said, accepted = _TABLE.run(self._state, event)
        if not accepted:
            raise RuntimeError(f"turn guard of {self.agent_id!r} lost track of its lock: {event} when {said}")
        return said

    def _refused(self) -> AgentCommError:
        return AgentCommError(f"agent {self.agent_id!r} did not become free in {self.wait_s:.0f}s")

    @contextmanager
    def hold(self) -> Iterator[None]:
        held = _HELD.get()
        if id(self) in held:
            self._step("ask_own")
            yield
            return
        self._step("ask")
        if not self._lock.acquire(timeout=-1 if self.wait_s is None else self.wait_s):
            self._step("expire")
            raise self._refused()
        self._step("granted")
        token = _HELD.set(held | {id(self)})
        try:
            yield
        finally:
            _HELD.reset(token)
            self._step("leave")  # before the lock is given back: the next holder's ``granted`` finds it free
            self._lock.release()

    @asynccontextmanager
    async def ahold(self) -> AsyncIterator[None]:
        held = _HELD.get()
        if id(self) in held:
            self._step("ask_own")
            yield
            return
        self._step("ask")
        # Poll without blocking a thread: a waiter that is cancelled (a request timed out) has acquired nothing,
        # so it cannot leave the lock held. A thread blocked in ``acquire`` would take it after the cancel.
        deadline = None if self.wait_s is None else time.monotonic() + self.wait_s
        delay = 0.001
        while not self._lock.acquire(blocking=False):
            if deadline is not None and time.monotonic() >= deadline:
                self._step("expire")
                raise self._refused()
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:  # a cancelled waiter has acquired nothing
                self._step("expire")
                raise
            delay = min(delay * 2, 0.02)
        self._step("granted")
        token = _HELD.set(held | {id(self)})
        try:
            yield
        finally:
            _HELD.reset(token)
            self._step("leave")
            self._lock.release()


__all__ = ["TurnGuard"]
