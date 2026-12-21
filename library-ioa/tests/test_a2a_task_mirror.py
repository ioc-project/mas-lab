# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The A2A task states of the server are mirrored in a table, and the table composes with the client's handshake."""

from __future__ import annotations

import asyncio
from itertools import product
from types import SimpleNamespace

import pytest
from a2a.types import Task, TaskState, TaskStatus
from library_ioa.plugins.a2a import task_mirror
from library_ioa.plugins.a2a.machines import HANDSHAKE
from library_ioa.plugins.a2a.server.executor import MasLabAgentExecutor, _MirroredQueue
from mas.runtime.machines import spec

INPUTS = [i.name for i in task_mirror.table().inputs]


def test_the_table_keeps_its_claims_and_is_total():
    assert spec.check_properties(task_mirror.table()) == []
    assert task_mirror.table().problems() == []
    reached = {state[0] for _names, state in _paths(3)}
    assert {"submitted", "working", "input_required", "auth_required", "completed", "failed", "canceled"} <= reached


def _paths(depth: int):
    """Every sequence of up to ``depth`` emissions the table takes from a new task, with the state it ends in."""
    machine = task_mirror.table()
    for n in range(1, depth + 1):
        for names in product(INPUTS, repeat=n):
            state = machine.initial()
            for name in names:
                state, _out, ok = machine.run(state, name)
                if not ok:
                    break
            else:
                yield names, state


def test_the_client_handshake_takes_every_answer_the_server_mirror_can_give():
    """Walk both tables together: the client is shown the task after the first call; an auth-required one is answered
    once, and the answer to that reply is the state the task is in at the end of the walk. The handshake never gets an
    input it has no rule for, and it refuses a reply only when the server asked for authentication a second time."""
    seen = refused = 0
    for names, (state, challenges) in _paths(5):
        first = next((i for i, n in enumerate(names) if n == "to_auth_required"), None)
        if first is None:
            _s, out, ok = HANDSHAKE.run(HANDSHAKE.initial(), task_mirror.client_input("completed"))
            assert ok and out == "pass", names
            continue
        if names[first + 1 : first + 2] != ("to_working",):
            continue  # no follow-up on the task: no reply, so no answer to it
        seen += 1
        hs, out, ok = HANDSHAKE.run(HANDSHAKE.initial(), task_mirror.client_input("auth_required"))
        assert ok and out == "open_channel", names
        hs, out, ok = HANDSHAKE.run(hs, "request")
        assert ok and out == "send", names
        hs, out, ok = HANDSHAKE.run(hs, "hook_silent")
        assert ok, names
        again = state == "auth_required"
        hs, out, ok = HANDSHAKE.run(hs, "reply_challenged" if again else "reply_final")
        assert ok == (not again), names
        if not ok:
            refused += 1
            assert out == "refuse_still_required" and challenges >= 2, names
        if challenges <= 1:
            assert ok, names
    assert seen > 100 and refused > 0


@pytest.mark.parametrize(
    ("emitted", "ends"),
    [
        ([TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING, TaskState.TASK_STATE_COMPLETED], "completed"),
        ([TaskState.TASK_STATE_AUTH_REQUIRED, TaskState.TASK_STATE_WORKING, TaskState.TASK_STATE_FAILED], "failed"),
        ([TaskState.TASK_STATE_WORKING, TaskState.TASK_STATE_INPUT_REQUIRED], "input_required"),
    ],
)
def test_the_adapter_follows_what_the_executor_emits(emitted, ends):
    mirror = task_mirror.TaskMirror()
    for state in emitted:
        mirror.observe(Task(id="t", context_id="c", status=TaskStatus(state=state)))
    assert mirror.name == ends and mirror.refused == []


def test_the_adapter_reports_an_emission_after_the_end_and_starts_from_the_sdk_task():
    mirror = task_mirror.TaskMirror(TaskState.TASK_STATE_COMPLETED)
    assert mirror.ended
    out = mirror.observe(Task(id="t", context_id="c", status=TaskStatus(state=TaskState.TASK_STATE_WORKING)))
    assert out == "late" and mirror.refused == ["to_working:late"] and mirror.name == "completed"
    assert mirror.observe(object()) == ""  # a message or an artifact names no state


class _Queue:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


def _context(task_id="t1", current=None):
    return SimpleNamespace(
        task_id=task_id,
        context_id="c1",
        current_task=current,
        call_context=None,
        get_user_input=lambda: "hi",
        configuration=None,
        message=None,
    )


def test_the_executor_enqueues_what_it_did_and_the_mirror_agrees_with_it():
    seen: list[task_mirror.TaskMirror] = []
    real = task_mirror.TaskMirror

    class Spy(real):
        __slots__ = ()

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            seen.append(self)

    import library_ioa.plugins.a2a.server.executor as module

    module.TaskMirror = Spy
    try:
        executor = MasLabAgentExecutor(lambda message, **kw: {"text": "done", "task_state": "completed"})
        queue = _Queue()
        asyncio.run(executor.execute(_context(), queue))
        assert [e.status.state for e in queue.events] == [TaskState.TASK_STATE_COMPLETED]
        assert seen[0].name == "completed" and seen[0].refused == []
        queue = _Queue()
        asyncio.run(executor.cancel(_context(), queue))
        assert seen[1].name == "canceled" and queue.events
    finally:
        module.TaskMirror = real


@pytest.mark.parametrize("sdk_task", [False, True])
def test_a_stream_enqueues_a_task_only_when_the_sdk_made_none(sdk_task):
    """The SDK's task exists when ``current_task`` is set: the executor adds status updates to it and the mirror, which
    starts in the SDK task's state, sees no created-twice emission."""
    submitted = TaskStatus(state=TaskState.TASK_STATE_SUBMITTED)
    current = Task(id="t1", context_id="c1", status=submitted) if sdk_task else None
    executor = MasLabAgentExecutor(lambda message, **kw: iter(["a", "b"]))
    queue = _Queue()
    mirror = task_mirror.TaskMirror(current.status.state if current else None)
    asyncio.run(executor._emit_stream(_context(current=current), _MirroredQueue(queue, mirror), iter(["a"])))
    created = [e for e in queue.events if isinstance(e, Task)]
    assert len(created) == (0 if sdk_task else 1)
    assert mirror.refused == [] and mirror.name == "completed"
