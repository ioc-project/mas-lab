#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Production MCP Tasks extension for long-running tool calls."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from mas.runtime.driver.tables import Driven
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CallToolRequestParams,
    CancelTaskRequestParams,
    GetTaskRequestParams,
    InputRequiredResult,
    RequestParams,
)
from pydantic import ConfigDict, Field

from library_ioa.plugins.mcp import machines

# What a task may do next (finish, cancel, take an answer) is the machine ``mcp_task``, driven by the loop: E-MCP
# runs the tool (``run_tool``) and stops the runner (``cancel_runner``) through ``_Runs``; the extension holds the
# record.
_TASK = Driven(machines.TASK, machines.TABLE)


class _Runs:
    """What E-MCP calls for one task: the tool callback (then the table is told it settled) and the runner."""

    def __init__(self, record: "TaskRecord", callback: Any = None, delay: float = 0.0) -> None:
        self.record, self.callback, self.delay = record, callback, delay

    async def run_tool(self) -> None:
        if self.callback is not None:
            await self.callback(self.record, self.delay)

    def cancel_runner(self) -> None:
        if self.record.runner is not None:
            self.record.runner.cancel()


async def _step(record: "TaskRecord", event: str, runs: _Runs | None = None) -> list[str]:
    """Steps of ``mcp_task`` from the record's status (re-read after each command, which may change it); the record
    takes the new status. Returns the output of every step the event caused."""

    def status() -> tuple[str, str]:
        return record.status, "none" if record.input_requests is None else "some"

    def keep(state: tuple) -> None:
        record.status = state[0]

    nxt, outs, _ = await _TASK.arun(status(), event, runs or _Runs(record), keep=keep, again=status)
    record.status = nxt[0]
    return outs


TASKS_EXTENSION = "io.modelcontextprotocol/tasks"


class UpdateTaskParams(RequestParams):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    task_id: str = Field(alias="taskId")
    input_responses: dict[str, Any] = Field(alias="inputResponses")


@dataclass
class TaskRecord:
    task_id: str
    name: str
    arguments: dict[str, Any]
    status: str = "working"
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z"))
    last_updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z"))
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    input_requests: dict[str, Any] | None = None
    runner: asyncio.Task[None] | None = None


def elicit_request(message: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "method": "elicitation/create",
        "params": {
            "message": message,
            "requestedSchema": {"type": "object", "properties": properties, "required": required},
        },
    }


def input_required(
    input_requests: dict[str, dict[str, Any]], request_state: dict[str, Any] | None = None
) -> InputRequiredResult:
    payload: dict[str, Any] = {"resultType": "input_required", "inputRequests": input_requests}
    if request_state is not None:
        import json

        payload["requestState"] = json.dumps(request_state, separators=(",", ":"))
    return InputRequiredResult.model_validate(payload)


class MCPTasksExtension(Extension):
    """Implement the MCP Tasks extension for configured tool names.

    The extension owns task lifecycle state and delegates task completion to an
    optional callback. The callback receives ``(record, delay)`` and may fill
    ``record.result`` or ``record.error`` before marking it complete.
    """

    identifier = TASKS_EXTENSION

    def __init__(
        self,
        task_tools: dict[str, str],
        *,
        finish: Any | None = None,
        input_requests: Any | None = None,
    ) -> None:
        self.task_tools = dict(task_tools)
        self._finish_callback = finish
        self._input_requests_callback = input_requests
        self._tasks: dict[str, TaskRecord] = {}

    def methods(self) -> tuple[MethodBinding, ...]:
        versions = frozenset({"2026-07-28"})
        return (
            MethodBinding("tasks/get", GetTaskRequestParams, self._get, versions),
            MethodBinding("tasks/update", UpdateTaskParams, self._update, versions),
            MethodBinding("tasks/cancel", CancelTaskRequestParams, self._cancel, versions),
        )

    @staticmethod
    def _negotiated(ctx: Any) -> bool:
        capabilities = ctx.session.client_capabilities
        return bool(capabilities and capabilities.extensions and TASKS_EXTENSION in capabilities.extensions)

    @staticmethod
    def _ack() -> dict[str, Any]:
        return {"resultType": "complete"}

    @staticmethod
    def _task_fields(record: TaskRecord) -> dict[str, Any]:
        return {
            "taskId": record.task_id,
            "status": record.status,
            "createdAt": record.created_at,
            "lastUpdatedAt": record.last_updated_at,
            "ttlMs": 60_000,
            "pollIntervalMs": 50,
        }

    def _detailed(self, record: TaskRecord) -> dict[str, Any]:
        response = {"resultType": "complete", **self._task_fields(record)}
        if record.result is not None:
            response["result"] = record.result
        if record.error is not None:
            response["error"] = record.error
        if record.input_requests is not None:
            response["inputRequests"] = record.input_requests
        return response

    def _require_tasks(self, ctx: Any) -> None:
        if not self._negotiated(ctx):
            raise MCPError(
                code=-32021,
                message="Missing required client capability",
                data={"requiredCapabilities": {"extensions": {TASKS_EXTENSION: {}}}},
            )

    def _record(self, task_id: str) -> TaskRecord:
        try:
            return self._tasks[task_id]
        except KeyError:
            raise MCPError(code=-32602, message="Unknown taskId", data={"taskId": task_id}) from None

    async def _finish(self, record: TaskRecord, delay: float) -> None:
        try:
            await asyncio.sleep(min(delay, 0.2))
            outs = await _step(record, "due", _Runs(record, self._finish_callback, delay))
            if outs[0] == "dropped":
                return
            if "default_result" in outs:
                label = str(record.arguments.get("label") or record.arguments.get("user_name") or "result")
                record.result = {
                    "resultType": "complete",
                    "content": [{"type": "text", "text": f"Computed {label}"}],
                    "isError": False,
                }
            record.last_updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        except asyncio.CancelledError:
            await _step(record, "stop_runner")
            record.last_updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    async def intercept_tool_call(self, params: CallToolRequestParams, ctx: Any, call_next: Any) -> Any:
        task_support = self.task_tools.get(params.name)
        if task_support is None:
            return await call_next(ctx)
        if not self._negotiated(ctx):
            if task_support == "required":
                self._require_tasks(ctx)
            return await call_next(ctx)

        arguments = params.arguments or {}
        if self._input_requests_callback is not None:
            pending = self._input_requests_callback(params, arguments)
            if pending is not None:
                return pending
        record = TaskRecord(task_id=str(uuid4()), name=params.name, arguments=arguments)
        self._tasks[record.task_id] = record
        if params.name == "confirm_delete":
            record.input_requests = {
                "confirm": elicit_request(
                    f"Confirm deletion of {record.arguments.get('filename', 'file')}",
                    {"confirm": {"type": "boolean"}},
                    ["confirm"],
                )
            }
            await _step(record, "needs_input")
        elif params.name == "multi_input":
            record.input_requests = {
                "first": elicit_request("First input", {"name": {"type": "string"}}, ["name"]),
                "second": elicit_request("Second input", {"confirm": {"type": "boolean"}}, ["confirm"]),
            }
            await _step(record, "needs_input")
        else:
            delay = float(record.arguments.get("seconds", 0.05))
            record.runner = asyncio.create_task(self._finish(record, delay))
        return {"resultType": "task", "content": [], **self._task_fields(record)}

    async def _get(self, ctx: Any, params: GetTaskRequestParams) -> dict[str, Any]:
        self._require_tasks(ctx)
        return self._detailed(self._record(params.task_id))

    async def _update(self, ctx: Any, params: UpdateTaskParams) -> dict[str, Any]:
        self._require_tasks(ctx)
        record = self._record(params.task_id)
        answered_all = record.input_requests is not None and set(record.input_requests) <= set(params.input_responses)
        if (await _step(record, "answer_all" if answered_all else "answer_partial"))[0] != "ignored":
            for key in params.input_responses:
                record.input_requests.pop(key, None)  # type: ignore[union-attr]
            if answered_all:
                record.input_requests = None
                record.result = {
                    "resultType": "complete",
                    "content": [{"type": "text", "text": "Input accepted"}],
                    "isError": False,
                }
            record.last_updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return self._ack()

    async def _cancel(self, ctx: Any, params: CancelTaskRequestParams) -> dict[str, Any]:
        self._require_tasks(ctx)
        record = self._record(params.task_id)
        if (await _step(record, "cancel"))[0] == "cancel_runner":
            record.last_updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return self._ack()
