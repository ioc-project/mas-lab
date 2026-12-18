#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``log`` lifecycle hook: one log line per event. No network, no file, no state."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, ClassVar

_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING}


class LogHook:
    """Writes ``hook <id>: <event> [<agent>]`` through the logger mas-ctl hands it, which masks revealed secrets."""

    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = False  # a log line is never worth making a start wait
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"level": {"type": "string", "enum": list(_LEVELS), "default": "info"}},
    }
    events: ClassVar[frozenset[str]] = frozenset(
        {"agent.opened", "agent.closed", "agent.failed", "run.started", "run.ended", "run.failed"}
    )

    def check(self, run: Any, params: Mapping[str, Any]) -> list[str]:
        return []

    def on(self, event: str, ctx: Any) -> None:
        level = _LEVELS[str((ctx.params or {}).get("level") or "info")]
        scope = f" [{ctx.binding.agent_id}]" if ctx.binding is not None else ""
        ctx.log.log(level, "hook %s: %s%s", ctx.hook_id, event, scope)
