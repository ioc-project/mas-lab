#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machines the MCP plugin ships (``*.machine.yaml`` next to this file) and E-MCP, which runs the commands of
``mcp_task`` (``run_tool``, ``cancel_runner``) in the code of the tasks extension. The group is served before the files
are loaded (a file that asks for a group nobody serves is refused)."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.driver.executors.ctx_calls import CtxCalls, table
from mas.runtime.machines.groups import serve_group
from mas.runtime.machines.spec import load_file

_HERE = Path(__file__).parent
serve_group("mcp", "E-MCP")
TASK = load_file(_HERE / "task.machine.yaml")
SETUP_BREAKER = load_file(_HERE / "setup_breaker.machine.yaml")
EXECUTOR = CtxCalls("E-MCP", "mcp")
TABLE = table(EXECUTOR)
