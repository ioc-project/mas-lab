#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A sync tool cancelled by the engine deadline keeps its thread, but not its ``tool_concurrency`` slot."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from mas.runtime.engine.tool_dispatch import aexecute_engine_tool
from mas.runtime.engine.tool_workers import ToolPlacement
from mas.runtime.reliability.classes import ClassifiedFailure


class _Provider:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()

    def has_tools(self) -> bool:
        return True

    def call_tool(self, name: str, arguments: dict[str, Any], **_: Any) -> str:
        if name == "slow":
            self.entered.set()
            self.release.wait(10)
            return "late"
        return "fast"


async def test_the_slot_of_a_timed_out_sync_tool_is_free_while_its_thread_runs() -> None:
    provider, placement = _Provider(), ToolPlacement(worker="thread", concurrency=1)
    with pytest.raises(ClassifiedFailure, match="timed out") as caught:
        await aexecute_engine_tool("slow", arguments={}, tool_provider=provider, placement=placement, timeout_s=0.05)
    assert caught.value.code == "TOOL_TIMEOUT"
    assert provider.entered.is_set() and not provider.release.is_set()  # the thread is still running
    out = await aexecute_engine_tool("quick", arguments={}, tool_provider=provider, placement=placement)
    assert out == "fast"  # not queued behind the slot of the timed-out call
    provider.release.set()
