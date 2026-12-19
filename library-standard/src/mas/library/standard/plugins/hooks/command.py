#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Command lifecycle hook: run a command when an exposure or a run opens or closes.

``argv`` is a list (no shell). ``{event}``, ``{agent_id}``, ``{name}``, ``{address}``, ``{did}`` and ``{a2a_url}`` in a
part are filled from the event and the agent's binding (an unknown value is an empty string). The command gets
``ctx.host_env`` (the environment mas-ctl lets a child inherit), the row's ``env``, and, when ``token`` is set, the
revealed secret in the variable ``token_var`` names.
A command that exits non-zero fails the hook; its output is not kept. The command must tolerate the same event twice.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from typing import Any, ClassVar

_FIELDS = ("agent_id", "name", "address", "did", "a2a_url")


class CommandHook:
    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = True  # a registration script must finish first; a row may say `blocking: false`
    events: ClassVar[frozenset[str]] = frozenset(
        {"agent.opened", "agent.closed", "agent.failed", "run.started", "run.ended", "run.failed"}
    )
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["argv"],
        "properties": {
            "argv": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
            "cwd": {"type": "string"},
            "env": {"type": "object", "additionalProperties": {"type": "string"}},
            "token": {"x-secret": True},
            "token_var": {"type": "string", "pattern": "^[A-Z_][A-Z0-9_]*$"},
            "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
        },
        "examples": [{"argv": ["true"]}],
    }

    def check(self, run: Any, params: Mapping[str, Any]) -> list[str]:
        if "token" in params and "token_var" not in params:
            return ["params.token needs params.token_var, the variable the command reads it from"]
        return []

    def on(self, event: str, ctx: Any) -> None:
        params = ctx.params
        values = {"event": event}
        for field in _FIELDS:
            values[field] = str(getattr(ctx.binding, field, "") or "") if ctx.binding else ""
        argv = [_fill(part, values) for part in params["argv"]]
        env = {**ctx.host_env, **params.get("env", {})}
        if "token" in params:
            env[params["token_var"]] = ctx.reveal(params["token"])
        try:
            done = subprocess.run(  # noqa: S603
                argv,
                cwd=params.get("cwd") or None,
                env=env,
                capture_output=True,
                timeout=float(params.get("timeout_s", 25)),
                check=False,
            )
        except FileNotFoundError:
            raise RuntimeError(f"command {argv[0]!r} not found") from None
        if done.returncode != 0:
            raise RuntimeError(f"command exited {done.returncode}")


def _fill(part: str, values: Mapping[str, str]) -> str:
    for key, value in values.items():
        part = part.replace("{" + key + "}", value)
    return part
