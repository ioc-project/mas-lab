#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Plan mode as a recipe over the control API: pause the session and disable its write tools (a spec revision)."""

from __future__ import annotations

from typing import Iterable

from mas.runtime.contracts.control import ControlContract

DEFAULT_WRITE_TOOLS = ("write", "edit", "bash", "shell")


def apply_plan_mode(
    control: ControlContract,
    session_id: str,
    *,
    write_tools: Iterable[str] = DEFAULT_WRITE_TOOLS,
) -> int:
    """Pause and disable write tools. Live spec, not a second loop. Returns the last spec revision."""
    control.pause(session_id, reason="plan_mode")
    revision = 0
    for name in write_tools:
        try:
            revision = int(control.disable_tool(session_id, name=name, reason="plan_mode"))
        except ValueError:
            continue
    return revision


def apply_default_mode(control: ControlContract, session_id: str) -> None:
    """Leave tools as restored; resume the session."""
    control.resume(session_id)
