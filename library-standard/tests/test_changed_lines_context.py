#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Context management: what is dropped when nothing fits, when the summary fails, and what is reported."""

from __future__ import annotations

from typing import Any

import pytest
from mas.library.standard.plugins.context import assembler
from mas.library.standard.plugins.context.conversation import SummarizingConversation
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.aio import settle
from mas.runtime.contracts.context_assembly import assemble_llm_messages
from test_provider_payload import _tool_turn

BIG = "x" * 4000


def test_a_summary_that_alone_is_over_the_budget_is_dropped() -> None:
    # kills: a summary kept although the request cannot carry it
    head = [{"role": "system", "content": BIG}]
    turns = [[{"role": "user", "content": "hi"}]]
    assert SummarizingConversation._fit(head, [], turns, 50) == []


def test_pinned_rows_go_last_and_only_when_still_over_the_budget() -> None:
    # kills: pinned rows dropped before the summary, or kept when they cannot fit
    small = [{"role": "system", "content": "pin"}]
    head = [{"role": "system", "content": BIG}]
    assert SummarizingConversation._fit(head, small, [], 100) == small
    pinned = [{"role": "system", "content": BIG}]
    assert SummarizingConversation._fit(head, pinned, [], 50) == []


def _past() -> list[dict[str, Any]]:
    past: list[dict[str, Any]] = []
    for i in range(4):
        past.extend(_tool_turn(f"call_{i}", content=f"result-{i}"))
    return past


async def test_a_summarizer_that_raises_keeps_the_last_round_verbatim() -> None:
    # kills: a failing summarizer losing the run, or older rows kept without a summary
    def boom(messages: list[dict[str, Any]]) -> str:
        raise RuntimeError("model down")

    past = _past()
    manager = SummarizingConversation(summary_threshold=1, keep_turns=1, summarize_fn=boom)
    assert await settle(manager.manage_history(past, budget_tokens=0)) == past[-4:]


async def test_a_summarizer_that_returns_no_text_keeps_the_last_round_verbatim() -> None:
    # kills: an empty summary row inserted in place of the dropped turns
    past = _past()
    manager = SummarizingConversation(summary_threshold=1, keep_turns=1, summarize_fn=lambda messages: "  ")
    assert await settle(manager.manage_history(past, budget_tokens=0)) == past[-4:]


def _history(n: int) -> list[dict[str, Any]]:
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(n)]


_WINDOW = {"spec": {"context_manager": {"type": "sliding_window", "params": {"keep_turns": 1}}}}


async def test_rows_the_manager_removed_are_reported_even_when_no_token_trim_ran() -> None:
    # kills: rows silently removed from the history the model sees, with no count anywhere
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(10))
    await assemble_llm_messages(ctx, manifest=_WINDOW, resolved_model="m")
    assert ctx.context_usage_trimmed == {"dropped_messages": 8}
    assert ctx.history_rows_dropped == 8


async def test_a_context_that_cannot_keep_the_count_still_reports_it() -> None:
    # kills: a context object that refuses the counter breaking the assembly
    class Frozen(AutoCtxAssembler):
        def __setattr__(self, name: str, value: Any) -> None:
            if name == "history_rows_dropped":
                raise AttributeError(name)
            super().__setattr__(name, value)

    ctx = Frozen(last_user_text="now", committed_messages=_history(10))
    await assemble_llm_messages(ctx, manifest=_WINDOW, resolved_model="m")
    assert ctx.context_usage_trimmed == {"dropped_messages": 8}
    assert not getattr(ctx, "history_rows_dropped", 0)


async def test_rows_the_manager_removed_are_reported_when_the_window_gives_no_trim_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # kills: the count of removed rows lost when the model's window is unknown and nothing is trimmed by tokens
    monkeypatch.setattr(assembler, "assembly_trimmer_params", lambda *a, **k: None)
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(10))
    await assemble_llm_messages(ctx, manifest=_WINDOW, resolved_model="m")
    assert ctx.context_usage_trimmed == {"dropped_messages": 8}


def test_the_pinned_rows_of_a_dropped_turn_outlast_the_turns_on_every_path() -> None:
    # kills: pinned skill rows that went with the oldest turn when nothing was compressed, but last when a summary was
    from test_skill_content_compaction import _activation_turn

    older = _activation_turn("c1", body="SKILLBODY")
    newer = [{"role": "user", "content": "q " + "y" * 400}, {"role": "assistant", "content": "a"}]
    kept = SummarizingConversation._fit([], [], [older, newer], 150)
    assert newer[0] in kept  # the newest turn stays
    assert not any(m is older[0] for m in kept)  # the older turn is gone
    assert any("SKILLBODY" in str(m.get("content")) for m in kept)  # but its pinned skill row is kept
    # and it goes only after every turn is gone and it still does not fit
    assert not any(
        "SKILLBODY" in str(m.get("content")) for m in SummarizingConversation._fit([], [], [older, newer], 8)
    )
