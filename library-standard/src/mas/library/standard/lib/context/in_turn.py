#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Fold the older tool rounds of the live turn into one summary.

The tool rounds of one turn (an assistant tool call and its results) are the working memory. When the request
reaches ``compaction.threshold_ratio`` of the input budget, every round but the newest ``keep_rounds`` is
summarized by the context manager's summarizer. The summary is kept on the session (``ctx.in_turn_summary``) with
the rows it covers, so the next model call of the turn reuses it and the summarizer runs again only when the
rounds that came after it reach the threshold again.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from mas.library.standard.lib.context.payload import tool_group_len
from mas.library.standard.plugins.context.token_budget import estimate_tokens


def tool_rounds(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split working-memory rows into rounds; a row that is not a tool call is a round of its own."""
    rounds: list[list[dict[str, Any]]] = []
    i = 0
    while i < len(rows):
        n = max(1, tool_group_len(rows, i))
        rounds.append(rows[i : i + n])
        i += n
    return rounds


def _fingerprint(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def _block(text: str, rounds: int) -> dict[str, Any]:
    return {"role": "system", "content": f"[Summary of {rounds} earlier tool round(s) of this turn]\n{text}"}


async def compact_in_turn(
    ctx: Any,
    rows: list[dict[str, Any]],
    *,
    cm: Any,
    params: dict[str, Any],
    budget_tokens: int,
    other_tokens: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """``(rows to send, report)``. The report is None when nothing was folded or tried."""
    cache = getattr(ctx, "in_turn_summary", None)
    covered, text, n_rounds = 0, "", 0
    if isinstance(cache, dict) and cache["rows"] <= len(rows) and _fingerprint(rows[: cache["rows"]]) == cache["fp"]:
        covered, text, n_rounds = cache["rows"], cache["text"], cache["rounds"]
    current = ([_block(text, n_rounds)] if text else []) + rows[covered:]
    before = estimate_tokens(current)
    if other_tokens + before <= params["threshold_ratio"] * budget_tokens:
        return current, None
    rounds = tool_rounds(rows[covered:])
    keep = params["keep_rounds"]
    # Keep fewer rounds when the newest ones alone are over the threshold: folding what could never fit anyway
    # leaves a request the provider refuses. One round is always kept (a call and its results cannot be split).
    limit = params["threshold_ratio"] * budget_tokens - other_tokens
    while keep > 1 and estimate_tokens([row for rnd in rounds[-keep:] for row in rnd]) > limit:
        keep -= 1
    if len(rounds) <= keep:
        return current, None
    old = [row for rnd in rounds[:-keep] for row in rnd]
    kept = [row for rnd in rounds[-keep:] for row in rnd]
    report: dict[str, Any] = {
        "reason": "threshold",
        "scope": "turn",
        "rows_before": len(current),
        "tokens_before": before,
        "threshold_ratio": params["threshold_ratio"],
    }
    summarize = getattr(cm, "summarize_rows", None)
    new_text = await summarize(([_block(text, n_rounds)] if text else []) + old) if callable(summarize) else None
    if new_text is None:
        report.update(summarized=False, rows_after=len(current), tokens_after=before)
        return current, report
    new_rounds = n_rounds + len(rounds) - keep
    covered += len(old)
    try:
        ctx.in_turn_summary = {
            "rows": covered,
            "fp": _fingerprint(rows[:covered]),
            "text": new_text,
            "rounds": new_rounds,
        }
    except (AttributeError, TypeError):
        pass
    out = [_block(new_text, new_rounds)] + kept
    report.update(summarized=True, rows_after=len(out), tokens_after=estimate_tokens(out))
    return out, report
