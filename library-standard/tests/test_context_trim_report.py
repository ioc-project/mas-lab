#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Dropped context is reported: the trim fills a report, and the assembler warns and records it."""

from __future__ import annotations

import logging
from typing import Any

from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.library.standard.plugins.context.token_budget import trim_messages_to_budget
from mas.runtime.contracts.context_assembly import assemble_llm_messages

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


def _manifest(**trimmer: Any) -> dict[str, Any]:
    params = {"max_tokens": 4000, **trimmer}
    return {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": params}}}}


async def test_on_trim_error_fails_the_call_instead_of_dropping_history() -> None:
    import pytest
    from mas.library.standard.plugins.context.assembler import ContextTrimmedError

    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(60))
    with pytest.raises(ContextTrimmedError, match="would be dropped.*on_trim: warn"):
        await assemble_llm_messages(ctx, manifest=_manifest(on_trim="error"), resolved_model="m")
    fits = AutoCtxAssembler(last_user_text="now", committed_messages=_history(2))
    await assemble_llm_messages(fits, manifest=_manifest(on_trim="error"), resolved_model="m")


async def test_a_newest_message_that_alone_does_not_fit_fails_the_call_in_every_mode() -> None:
    import pytest
    from mas.library.standard.plugins.context.assembler import ContextTrimmedError

    huge = "x" * 100_000
    for params in ({}, {"on_trim": "warn"}, {"on_trim": "error"}):
        ctx = AutoCtxAssembler(last_user_text=huge, committed_messages=[])
        with pytest.raises(ContextTrimmedError, match="alone.*return less from the tool"):
            await assemble_llm_messages(ctx, manifest=_manifest(**params), resolved_model="m")


async def test_the_summarizing_manager_trims_the_turns_it_keeps_to_the_token_budget() -> None:
    # Kills: recent turns returned over the token budget with nothing said.
    from mas.library.standard.plugins.context.conversation import SummarizingConversation
    from mas.runtime.contracts.content_types import estimate_prompt_tokens

    history = _history(12)
    manager = SummarizingConversation(keep_turns=6)
    budget = estimate_prompt_tokens(history) // 4
    kept = await manager.manage_history(history, budget)
    assert kept and estimate_prompt_tokens(kept) <= budget
    assert kept == history[len(history) - len(kept) :]
