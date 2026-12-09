#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Dropped context is reported: the trim fills a report, and the assembler warns and records it."""

from __future__ import annotations

import logging
from typing import Any

from mas.library.standard.plugins.context.token_budget import trim_messages_to_budget
from mas.runtime.boundary.context.assemble import assemble_llm_messages
from mas.runtime.driver.mocks import AutoCtxAssembler

_MANIFEST = {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000}}}}}


def _history(n: int) -> list[dict[str, Any]]:
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}-" + "x" * 300} for i in range(n)]


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "context trimmed" in r.getMessage()
    ]


def test_trim_report_holds_the_count_budget_and_window() -> None:
    report: dict[str, Any] = {}
    kept = trim_messages_to_budget(_history(60), max_tokens=4000, report=report)
    assert report["dropped_messages"] == 60 - len(kept) > 0
    assert report["window_tokens"] == 4000
    assert 0 < report["budget_tokens"] <= 4000


def test_trim_report_stays_empty_when_nothing_is_dropped() -> None:
    report: dict[str, Any] = {}
    assert len(trim_messages_to_budget(_history(2), max_tokens=4000, report=report)) == 2
    assert report == {}


async def test_assembler_warns_once_then_only_when_more_is_dropped_and_records_the_trim(caplog) -> None:
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(60))
    with caplog.at_level(logging.WARNING):
        await assemble_llm_messages(ctx, manifest=_MANIFEST, resolved_model="m")
        dropped = ctx.context_usage_trimmed["dropped_messages"]
        await assemble_llm_messages(ctx, manifest=_MANIFEST, resolved_model="m")
        assert len(_warnings(caplog)) == 1
        ctx.committed_messages = _history(70)
        await assemble_llm_messages(ctx, manifest=_MANIFEST, resolved_model="m")
    warned = _warnings(caplog)
    assert len(warned) == 2
    assert warned[0].startswith(f"context trimmed: dropped {dropped} message(s)")
    assert ctx.context_usage_trimmed["token_scale"] == 1.0
