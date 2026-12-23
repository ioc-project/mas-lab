#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A fake tool-call body for the tool cache and scheduler tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, ClassVar

from mas.runtime.layers.call import CALL, announce, tool_call_of
from mas.runtime.layers.call import tool_call as current_tool_call
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


class FakeToolBody:
    """Runs a tool by name, counts the runs and offers the hooks a tool provider would."""

    owns_call_identity: ClassVar[bool] = True

    def __init__(
        self, results: dict[str, Any] | None = None, hooks: dict[str, dict[str, Callable]] | None = None
    ) -> None:
        self.results = results or {}
        self.hooks = hooks or {}
        self.runs: list[tuple[str, dict[str, Any]]] = []
        self.started: list[int] = []  # the call ids, in the order the tool began
        self.delay_s = 0.0
        self.running = 0
        self.peak = 0
        self.ctx = None

    def tool_hook(self, tool: str, hook: str) -> Callable | None:
        found = self.hooks.get(tool, {}).get(hook)
        return found

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        flight = current_tool_call()
        assert flight is not None
        self.runs.append((flight.name, dict(flight.payload)))
        self.started.append(io.correlation_id)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
        finally:
            self.running -= 1
        result = self.results.get(flight.name, "ok")
        if isinstance(result, EngineIoReturn):
            return result.model_copy(update={"correlation_id": io.correlation_id})
        return EngineIoReturn(
            correlation_id=io.correlation_id, response_kind="TOOL_RESULT", next_step="LLM_CALL", text=str(result)
        )


@contextmanager
def tool_call(name: str, arguments: dict[str, Any] | None = None, call: int = 1):
    token = announce(tool_call_of(name, arguments or {}, owner=1, cid=call))
    try:
        yield InvokeEngineIo(op="TOOL_CALL", correlation_id=call)
    finally:
        CALL.reset(token)


VERSIONED = {"cache_fingerprint": lambda: "v:1"}
