#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Human-readable HITL decision brief and choice labels for the CLI and the TUI."""

from __future__ import annotations

import json

from mas.runtime.schema.egress import EmitHitlRequest
from mas.runtime.schema.hitl import HitlResolveChoice

HITL_CHOICE_HELP: dict[HitlResolveChoice, str] = {
    HitlResolveChoice.ALLOW: "Run the tool now (same as SCHEDULE)",
    HitlResolveChoice.SCHEDULE: "Run the tool now",
    HitlResolveChoice.BLOCK: "Do not run; end the turn with the operator denial (optional steering is appended)",
    HitlResolveChoice.SKIP: "Do not run; optional steering text is sent as the tool result",
    HitlResolveChoice.TERMINATE: "Stop the agent run",
}


def format_hitl_choice_help(offered: list[HitlResolveChoice]) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for choice in offered:
        if choice == HitlResolveChoice.SCHEDULE and HitlResolveChoice.ALLOW in offered:
            continue
        label = choice.value
        if label in seen:
            continue
        seen.add(label)
        help_text = HITL_CHOICE_HELP.get(choice, "")
        if help_text:
            lines.append(f"  {label}: {help_text}")
        else:
            lines.append(f"  {label}")
    return "\n".join(lines)


def format_hitl_brief(request: EmitHitlRequest) -> str:
    """Human-readable decision brief for CLI / TUI."""
    lines = [
        f"request_id={request.request_id}  type={request.question_type.value}",
        f"question: {request.question}",
    ]
    data = request.context_data or {}
    if data.get("user_message"):
        lines.append(f"user: {data['user_message']}")
    if data.get("tool_name"):
        lines.append(f"tool: {data['tool_name']}")
    if data.get("tool_arguments"):
        try:
            args = json.dumps(data["tool_arguments"], ensure_ascii=False)
        except TypeError:
            args = str(data["tool_arguments"])
        lines.append(f"arguments: {args}")
    if data.get("tool_result_preview"):
        lines.append(f"result: {data['tool_result_preview']}")
    if data.get("pending_schedule") and data.get("pending_schedule") != "NONE":
        lines.append(f"schedule: {data['pending_schedule']}")
    if data.get("destructive") is not None:
        lines.append(f"destructive: {data['destructive']}")
    offered = ", ".join(a.value for a in (request.offered_actions or []))
    if offered:
        lines.append(f"choices: {offered}")
        help_block = format_hitl_choice_help(list(request.offered_actions or []))
        if help_block.strip():
            lines.append(help_block)
    return "\n".join(lines)
