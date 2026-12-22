# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""The control logic of the MCP task lifecycle and the A2A same-task handshake is run from their machine specs."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from a2a.types.a2a_pb2 import Message, StreamResponse, TaskState
from library_ioa.plugins.a2a import handshake
from library_ioa.plugins.a2a import machines as a2a_machines
from library_ioa.plugins.mcp import machines as mcp_machines
from library_ioa.plugins.mcp.tasks import MCPTasksExtension, TaskRecord, _step
from library_ioa.plugins.slim import machines as slim_machines
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.driver.loop import NeedsLoop
from mas.runtime.driver.tables import Driven
from mas.runtime.edge.bus import UndeclaredAnswer
from mas.runtime.machines import checks, groups, spec
from mas.runtime.machines.effects import REGISTRY


@pytest.mark.parametrize(
    "machine",
    [
        mcp_machines.TASK,
        mcp_machines.SETUP_BREAKER,
        a2a_machines.HANDSHAKE,
        slim_machines.LINK,
    ],
    ids=lambda m: m.name,
)
def test_the_machines_keep_their_claims(machine):
    assert spec.check_properties(machine) == []


def test_each_plugin_serves_its_own_group_under_its_own_executor_and_ships_its_files():
    assert {g: groups.EXECUTOR_OF_GROUP[g] for g in ("mcp", "a2a", "slim")} == {
        "mcp": "E-MCP",
        "a2a": "E-A2A",
        "slim": "E-SLIM",
    }
    assert set(mcp_machines.TABLE) == {"Do.mcp.run_tool", "Do.mcp.cancel_runner"}
    assert set(a2a_machines.TABLE) == {"Do.a2a.send_reply"} and set(slim_machines.TABLE) == {"Do.slim.close_connection"}
    shipped = spec.shipped()
    for machine in (mcp_machines.TASK, mcp_machines.SETUP_BREAKER, a2a_machines.HANDSHAKE, slim_machines.LINK):
        assert shipped[machine.name].sha256 == machine.sha256
        assert checks.executor_problems(machine) == [] and checks.answer_problems(machine) == []
    assert dict(mcp_machines.TASK.on_return) == {"mcp.run_tool": "settled"}


def test_a_sync_loop_refuses_a_tool_that_waits_on_an_event_loop():
    class Tool:
        async def run_tool(self) -> None: ...

    with pytest.raises(NeedsLoop):
        Driven(mcp_machines.TASK, mcp_machines.TABLE).run(("working", "none"), "due", Tool())


def test_the_async_loop_runs_the_tool_and_feeds_the_answer():
    seen: list[str] = []

    class Runs:
        async def run_tool(self) -> None:
            await asyncio.sleep(0)
            seen.append("tool")

        def cancel_runner(self) -> None:
            seen.append("cancel")

    task = Driven(mcp_machines.TASK, mcp_machines.TABLE)

    async def go():
        a = await task.arun(("working", "none"), "due", Runs())
        b = await task.arun(("input_required", "some"), "cancel", Runs())
        c = await task.arun(("cancelled", "none"), "due", Runs())
        return a, b, c

    a, b, c = asyncio.run(go())
    assert a == (("completed", "none"), ["run", "default_result"], True)
    assert b == (("cancelled", "some"), ["cancel_runner"], True)
    assert c[1] == ["dropped"] and seen == ["tool", "cancel"]


def test_the_state_is_read_again_before_each_answer_when_the_owner_says_so():
    class Runs:
        async def run_tool(self) -> None:
            record["status"] = "failed"  # the callback ended the task itself

    record = {"status": "working"}
    task = Driven(mcp_machines.TASK, mcp_machines.TABLE)

    async def go():
        return await task.arun(("working", "none"), "due", Runs(), again=lambda: (record["status"], "none"))

    state, outs, _ = asyncio.run(go())
    assert outs == ["run", "keep"] and state[0] == "failed"


def test_the_setup_breaker_asks_for_nothing_and_is_stepped_directly():
    breaker = Driven(mcp_machines.SETUP_BREAKER, mcp_machines.TABLE)
    assert not breaker.asks
    params = breaker.machine.params_for(limit=2)
    assert breaker.run((2,), "ask", None, params) == (breaker.machine.run((2,), "ask", params)[0], ["closed"], True)


def test_the_slim_link_asks_to_close_its_connection_at_the_limit():
    link = Driven(slim_machines.LINK, slim_machines.TABLE)

    class Conn:
        closed = 0

        def close_connection(self) -> None:
            self.closed += 1

    conn, state = Conn(), (0, "no")
    params = link.machine.params_for(limit=3)
    for expected in ("backoff", "backoff", "drop", "dropped"):
        state, out, _ = link.fire(state, "read_failed", conn, params)
        assert out == expected
    assert conn.closed == 2 and state == (3, "yes")


def test_an_answer_the_handshake_effect_does_not_declare_is_refused():
    machine = a2a_machines.HANDSHAKE
    registry = {"a2a.send_reply": replace(REGISTRY["a2a.send_reply"], answers=("surprise",))}
    with pytest.raises(UndeclaredAnswer, match="surprise"):
        checks.raise_undeclared(machine, registry)


def _record(**kw) -> TaskRecord:
    return TaskRecord(task_id="t", name="n", **{"arguments": {}, **kw})


def _ext(**kw) -> MCPTasksExtension:
    return MCPTasksExtension({"slow": "optional"}, **kw)


def _params(**kw):
    return SimpleNamespace(task_id="t", **kw)


def _run(coro):
    return asyncio.run(coro)


def test_cancel_ends_an_unfinished_task_and_leaves_a_finished_one():
    ext = _ext()
    for status, expected in [
        ("working", "cancelled"),
        ("input_required", "cancelled"),
        ("completed", "completed"),
        ("failed", "failed"),
    ]:
        ext._tasks["t"] = _record(status=status)
        out = _run(_step(ext._tasks["t"], "cancel"))[0]
        assert ext._tasks["t"].status == expected
        assert out == ("ack" if status in {"completed", "failed"} else "cancel_runner")


def test_a_due_cancelled_task_is_dropped_and_a_working_one_completes_with_the_default_result():
    async def go():
        ext = _ext()
        done = _record(arguments={"label": "x"})
        await ext._finish(done, 0)
        gone = _record(status="cancelled")
        await ext._finish(gone, 0)
        return done, gone

    done, gone = _run(go())
    assert done.status == "completed" and done.result["content"][0]["text"] == "Computed x"
    assert gone.status == "cancelled" and gone.result is None


def test_a_callback_that_ends_the_task_keeps_its_status():
    async def fail(record, delay):
        record.status = "failed"

    async def go():
        record = _record()
        await _ext(finish=fail)._finish(record, 0)
        return record

    record = _run(go())
    assert record.status == "failed" and record.result is None


def test_a_cancelled_runner_marks_the_task_cancelled():
    async def slow(record, delay):
        await asyncio.sleep(10)

    async def go():
        record = _record()
        task = asyncio.create_task(_ext(finish=slow)._finish(record, 0))
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return record

    assert _run(go()).status == "cancelled"


def test_answers_complete_a_task_only_when_they_cover_every_request():
    ext = _ext()
    ctx = SimpleNamespace(
        session=SimpleNamespace(client_capabilities=SimpleNamespace(extensions={"io.modelcontextprotocol/tasks": {}}))
    )
    record = _record(status="input_required", input_requests={"a": {}, "b": {}})
    ext._tasks["t"] = record
    _run(ext._update(ctx, _params(input_responses={"a": 1})))
    assert record.status == "input_required" and set(record.input_requests) == {"b"}
    _run(ext._update(ctx, _params(input_responses={"b": 1})))
    assert record.status == "completed" and record.input_requests is None
    assert record.result["content"][0]["text"] == "Input accepted"
    _run(ext._update(ctx, _params(input_responses={"b": 1})))  # a finished task takes no more answers
    assert record.status == "completed"


def _auth_required() -> list[StreamResponse]:
    response = StreamResponse()
    response.task.id = "task-1"
    response.task.status.state = TaskState.TASK_STATE_AUTH_REQUIRED
    return [response]


def _result() -> list[StreamResponse]:
    return [StreamResponse(message=Message(message_id="m"))]


class _Hook:
    def __init__(self, replies: int) -> None:
        self.replies = replies

    async def established(self, session):
        for _ in range(self.replies):
            await session.request("m", {})
        return {}


def _sender(answers):
    async def send(message):
        return answers

    return send


def test_a_hook_answers_once_and_the_peer_result_is_the_result_of_the_send():
    assert _run(handshake.complete(_auth_required(), _Hook(1), _sender(_result()))) == _result()


def test_without_a_hook_or_a_challenge_the_answer_passes_as_it_is():
    asked = _auth_required()
    assert _run(handshake.complete(asked, None, _sender(_result()))) is asked
    assert _run(handshake.complete(_result(), _Hook(1), _sender(_result()))) == _result()


def test_a_second_reply_is_refused_a_silent_hook_is_refused_and_a_peer_that_asks_again_is_refused():
    with pytest.raises(AgentCommError, match="one reply per send"):
        _run(handshake.complete(_auth_required(), _Hook(2), _sender(_result())))
    with pytest.raises(AgentCommError, match="sent no reply"):
        _run(handshake.complete(_auth_required(), _Hook(0), _sender(_result())))
    with pytest.raises(AgentCommError, match="still requires authentication"):
        _run(handshake.complete(_auth_required(), _Hook(1), _sender(_auth_required())))


class _Link:
    """The attributes of a SLIM link that ``SlimInbound._link`` reads and writes."""

    _read_errors = 0
    _need_reconnect = False
    _link = None
    _keep_link = None

    def close_connection(self) -> None:
        self.closed = getattr(self, "closed", 0) + 1


def _slim_link():
    from library_ioa.plugins.slim.inbound import SlimInbound

    link = _Link()
    link._link = SlimInbound._link.__get__(link)
    link._keep_link = SlimInbound._keep_link.__get__(link)
    return link


def test_a_slim_link_marks_itself_at_the_fifth_failure_in_a_row_and_a_good_read_clears_the_count():
    from library_ioa.plugins.slim.actor import MAX_READ_ERRORS

    link = _slim_link()
    for _ in range(MAX_READ_ERRORS - 1):
        assert link._link("read_failed") == "backoff"
    assert link._link("read_ok") == "ok" and link._read_errors == 0
    outs = [link._link("read_failed") for _ in range(MAX_READ_ERRORS + 2)]
    assert outs == ["backoff"] * (MAX_READ_ERRORS - 1) + ["drop", "dropped", "dropped"]
    assert link._need_reconnect and link._read_errors == MAX_READ_ERRORS
    link._link("reconnected")
    assert (link._read_errors, link._need_reconnect) == (0, False)
    link._link("link_lost")
    assert link._need_reconnect


def test_an_mcp_scope_fails_closed_after_two_refused_setups_in_a_row():
    from library_ioa.plugins.mcp.client import _closed, _refused

    count = 0
    assert not _closed(count)
    count = _refused(count)
    assert not _closed(count)
    count = _refused(count)
    assert _closed(count)
    assert _refused(count) == count  # more refusals change nothing
