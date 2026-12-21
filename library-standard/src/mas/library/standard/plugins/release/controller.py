#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One layer's policy, with a bounded decision and a bounded cleanup.

Every decision has a deadline the controller enforces itself, so a policy that ignores cancellation and answers ALLOW
after the deadline cannot release anything. A timeout, an exception, a bad answer, a closed controller and a DENY all
refuse with a value-free code. A policy's own error text is never kept: it may hold the content it judged.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re

from mas.library.standard.lib.stack.errors import ReleaseRefused
from mas.library.standard.plugins.release.policy import Candidate, Decision, Outcome, ReleasePolicy
from mas.runtime.boundary.obs.records import publish_record

logger = logging.getLogger(__name__)

_CODE = re.compile(r"[a-z0-9_]{1,32}")
DEFAULT_TIMEOUT = 30.0
_STATUSES = frozenset({"timeout", "cancelled", "closed", "error"})


class ReleaseController:
    """Ask ``policy`` about each candidate; return when it is allowed, raise :class:`ReleaseRefused` otherwise."""

    def __init__(self, policy: ReleasePolicy, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        valid = isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
        if not valid or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("release timeout must be a finite number of seconds above 0")
        self.policy = policy
        self.timeout = float(timeout)
        self._pending: set[asyncio.Task[Decision]] = set()
        self._closed = False
        self._closing = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    async def release(self, candidate: Candidate) -> str:
        """The code of an allowed candidate; :class:`ReleaseRefused` for anything else."""
        outcome, code = "denied", "denied"
        pending: asyncio.Task[Decision] | None = None
        closing = asyncio.create_task(self._closing.wait())
        loop = self._loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        try:
            if self._closed:
                code = "closed"
                raise ReleaseRefused(code)
            pending = asyncio.create_task(self.policy.decide(candidate))
            self._pending.add(pending)
            pending.add_done_callback(self._done)
            done, _ = await asyncio.wait((pending, closing), timeout=self.timeout, return_when=asyncio.FIRST_COMPLETED)
            # A cancelled policy may catch the cancellation and still answer ALLOW after its deadline: the answer of
            # a policy that was told to stop is not an authorization.
            if self._closed:
                code = "closed"
                raise ReleaseRefused(code)
            if pending not in done or loop.time() >= deadline:
                code = "timeout"
                raise ReleaseRefused(code)
            decision = pending.result()
            if not isinstance(decision, Decision) or not isinstance(decision.allow, bool):
                code = "error"
                raise ReleaseRefused(code)
            code = decision.code if _CODE.fullmatch(str(decision.code)) else ("allowed" if decision.allow else "denied")
            if not decision.allow:
                raise ReleaseRefused("denied")
            outcome = "ok"
            return code
        except ReleaseRefused:
            raise
        except asyncio.CancelledError:
            code = "cancelled"
            raise
        except Exception:
            code = "error"
            raise ReleaseRefused(code) from None
        finally:
            closing.cancel()
            if pending is not None and not pending.done():
                pending.cancel()
            _emit(candidate, outcome, code)
            self._tell(candidate, outcome, code)

    def _tell(self, candidate: Candidate, outcome: str, code: str) -> None:
        """Hand the policy the final outcome of this candidate; its failure changes nothing."""
        allowed = outcome == "ok"
        status = "allowed" if allowed else code if code in _STATUSES else "denied"
        try:
            self.policy.on_release(
                Outcome(
                    agent_id=candidate.agent_id,
                    recipient=candidate.recipient,
                    task_id=candidate.task_id,
                    context_id=candidate.context_id,
                    operation=candidate.operation,
                    direction=candidate.direction,
                    status=status,
                    payload=candidate.payload if allowed else None,
                )
            )
        except Exception:
            logger.warning("release policy on_release failed", exc_info=False)

    def _done(self, task: asyncio.Task[Decision]) -> None:
        self._pending.discard(task)
        if not task.cancelled():
            task.exception()  # retrieve a late failure without logging what the policy said

    async def aclose(self) -> None:
        """Cancel the pending decisions and close the policy, within one timeout."""
        if self._closed:
            return
        self._closed = True
        self._closing.set()
        pending = tuple(self._pending)
        for task in pending:
            task.cancel()
        cleanup = asyncio.create_task(self.policy.aclose())
        cleanup.add_done_callback(self._cleanup_done)
        tasks = (*pending, cleanup)
        try:
            _, unfinished = await asyncio.wait(tasks, timeout=self.timeout)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
        if unfinished:
            logger.warning("release policy cleanup exceeded its deadline")

    def close(self) -> None:
        """The sync way to :meth:`aclose`, for a layer that stops from a thread or from the loop it served on."""
        loop = self._loop
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        if loop is None or loop.is_closed() or not loop.is_running():
            if here is None:
                asyncio.run(self.aclose())
                return
            loop = here  # a loop runs in this thread but never served a decision: clean up on it
        if here is loop:
            task = loop.create_task(self.aclose())
            self._cleanup_tasks.add(task)
            task.add_done_callback(self._cleanup_tasks.discard)
            return
        asyncio.run_coroutine_threadsafe(self.aclose(), loop).result(timeout=self.timeout + 1)

    @staticmethod
    def _cleanup_done(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning("release policy cleanup failed")


def _emit(candidate: Candidate, outcome: str, code: str) -> None:
    """One value-free event for each decision: who, what kind of exchange, the outcome and a closed code."""
    publish_record(
        {
            "kind": "release.decision",
            "source": "release",
            "actor": candidate.agent_id,
            "operation": candidate.operation,
            "direction": candidate.direction,
            "outcome": outcome,
            "code": code,
        }
    )
