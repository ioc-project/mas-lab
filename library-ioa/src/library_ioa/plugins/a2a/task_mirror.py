#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The adapter of the A2A task mirror: the SDK owns the task; this steps ``a2a_task`` on what the server emits.

The server's executor enqueues events (a task, a status update, a message, an artifact); the SDK's store turns them into
the task. :class:`TaskMirror` reads the state each event names, steps the table of ``task.machine.yaml`` and keeps the
emissions the table refuses in :attr:`TaskMirror.refused`; it never changes what is enqueued. :func:`client_input` is
the other half of the composition: what the client's ``a2a_handshake`` machine is fed when it is shown a state of the
task, so that the two tables can be walked together (the test of this module does).
"""

from __future__ import annotations

import logging
from functools import cache
from pathlib import Path
from typing import Any

from a2a.types import TaskState
from mas.runtime.machines.spec import Machine, load_file

logger = logging.getLogger(__name__)

_INPUT = {
    TaskState.TASK_STATE_SUBMITTED: "to_submitted",
    TaskState.TASK_STATE_WORKING: "to_working",
    TaskState.TASK_STATE_INPUT_REQUIRED: "to_input_required",
    TaskState.TASK_STATE_AUTH_REQUIRED: "to_auth_required",
    TaskState.TASK_STATE_COMPLETED: "to_completed",
    TaskState.TASK_STATE_FAILED: "to_failed",
    TaskState.TASK_STATE_CANCELED: "to_canceled",
}
_NAME = {
    "submitted": TaskState.TASK_STATE_SUBMITTED,
    "working": TaskState.TASK_STATE_WORKING,
    "input_required": TaskState.TASK_STATE_INPUT_REQUIRED,
    "auth_required": TaskState.TASK_STATE_AUTH_REQUIRED,
    "completed": TaskState.TASK_STATE_COMPLETED,
    "failed": TaskState.TASK_STATE_FAILED,
    "canceled": TaskState.TASK_STATE_CANCELED,
}
ENDED = frozenset({"completed", "failed", "canceled"})


@cache
def table() -> Machine:
    """The checked ``a2a_task`` table (one object, shared)."""
    return load_file(Path(__file__).with_name("task.machine.yaml"))


def state_of(event: Any) -> int | None:
    """The task state an event names, or ``None`` when it names none (a message, an artifact)."""
    kind = type(event).__name__
    if kind == "Task" or kind == "TaskStatusUpdateEvent":
        return event.status.state if event.status.state in _INPUT else None
    return None


class TaskMirror:
    """One task's state in the table; ``observe`` steps it on an emitted event."""

    __slots__ = ("state", "refused")

    def __init__(self, current: int | None = None) -> None:
        """``current``: the state the task is in when the executor is called (the SDK may have created it)."""
        machine = table()
        self.state = machine.initial()
        self.refused: list[str] = []
        if current in _INPUT:
            self.state, _out, _ok = machine.run(self.state, _INPUT[current])

    @property
    def name(self) -> str:
        return self.state[0]

    @property
    def ended(self) -> bool:
        return self.state[0] in ENDED

    def observe(self, event: Any) -> str:
        """Step the table on ``event``; the word it says (``""`` for an event that names no state)."""
        state = state_of(event)
        if state is None:
            return ""
        self.state, out, accepted = table().run(self.state, _INPUT[state])
        if not accepted:
            self.refused.append(f"{_INPUT[state]}:{out}")
            logger.debug("a2a task: the emission %s is refused after %s (%s)", _INPUT[state], self.state[0], out)
        return out


def client_input(state: str) -> str:
    """The input of the client's ``a2a_handshake`` for an answer in this state of the task: an auth-required task is a
    challenge (when a hook can answer it), every other state is passed on."""
    return "challenge" if state == "auth_required" else "pass_through"
