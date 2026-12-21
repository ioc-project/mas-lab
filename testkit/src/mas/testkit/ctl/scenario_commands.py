#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Replay mas-lab tutorial scenario YAML commands against v2 CLIs."""

from __future__ import annotations

import re

# v2 CLI mapping: mas-ctl owns validate + chat (replaces mas-runtime run-agent).
_REWRITES: tuple[tuple[str, str], ...] = (
    (r"\bmas-runtime validate\b", "mas-ctl validate"),
    (r"\bmas-runtime run-agent\b", "mas-ctl chat"),
)


def rewrite_command_for_v2(command: str) -> str:
    cmd = " ".join(command.split())
    for pattern, repl in _REWRITES:
        cmd = re.sub(pattern, repl, cmd)
    if "mas-ctl" in cmd:
        cmd = re.sub(r"--overlay\b", "-o", cmd)
    return _hoist_mas_ctl_global_flags(cmd)


def _hoist_mas_ctl_global_flags(command: str) -> str:
    """Move ``-v`` before the mas-ctl subcommand (global Click option)."""
    m = re.match(r"mas-ctl\s+(chat|validate|run-mas|compose|plan)(\s+.*)?$", command)
    if not m:
        return command
    sub, rest = m.group(1), m.group(2) or ""
    flags: list[str] = []
    while True:
        vm = re.search(r"(?:^|\s)(-v)\b", rest)
        if not vm:
            break
        flags.append("-v")
        rest = (rest[: vm.start()] + rest[vm.end() :]).strip()
    if not flags:
        return command
    prefix = " ".join(flags)
    return f"mas-ctl {prefix} {sub} {rest}".strip()
