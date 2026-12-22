#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Live-turn tool rounds are folded into one summary at the compaction threshold (offline)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from mas.library.standard.lib.context.history_budget import compaction_params, fill_context_manager_defaults
from mas.library.standard.lib.context.in_turn import compact_in_turn, tool_rounds

PARAMS = {"in_turn": "summarize", "threshold_ratio": 0.5, "keep_rounds": 1}


def _round(i: int, size: int = 400) -> list[dict[str, Any]]:
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": f"c{i}", "function": {"name": "t", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size},
    ]


class _Cm:
    def __init__(self, reply: str | None = "short summary") -> None:
        self.reply, self.calls = reply, []

    async def summarize_rows(self, rows: list[dict[str, Any]]) -> str | None:
        self.calls.append(rows)
        return self.reply


def _run(ctx: Any, rows: list[dict[str, Any]], cm: Any, budget: int = 400):
    return asyncio.run(compact_in_turn(ctx, rows, cm=cm, params=PARAMS, budget_tokens=budget, other_tokens=0))


def test_rounds_keep_a_call_with_its_results() -> None:
    rows = _round(1) + _round(2)
    assert [len(r) for r in tool_rounds(rows)] == [2, 2]


def test_below_the_threshold_nothing_is_folded() -> None:
    ctx, cm = SimpleNamespace(in_turn_summary=None), _Cm()
    out, report = _run(ctx, _round(1, 10), cm, budget=10_000)
    assert report is None and not cm.calls and len(out) == 2


def test_older_rounds_become_one_summary_and_the_newest_stay() -> None:
    ctx, cm = SimpleNamespace(in_turn_summary=None), _Cm()
    rows = _round(1) + _round(2) + _round(3)
    out, report = _run(ctx, rows, cm)
    assert out[0]["role"] == "system" and "short summary" in out[0]["content"] and "2 earlier" in out[0]["content"]
    assert out[1:] == _round(3)
    assert report["summarized"] is True and report["rows_before"] == 6 and report["rows_after"] == 3
    # next call of the turn: the summary is reused, the summarizer does not run again
    out2, report2 = _run(ctx, rows + _round(4, 10), cm, budget=10_000)
    assert report2 is None and len(cm.calls) == 1
    assert out2[0] == out[0] and out2[1:] == _round(3) + _round(4, 10)


def test_no_summary_means_nothing_is_dropped_here_and_the_attempt_is_reported() -> None:
    ctx = SimpleNamespace(in_turn_summary=None)
    rows = _round(1) + _round(2)
    out, report = _run(ctx, rows, _Cm(reply=None))
    assert out == rows and report["summarized"] is False
    out, report = _run(SimpleNamespace(in_turn_summary=None), rows, object())
    assert out == rows and report["summarized"] is False


def test_the_defaults_are_filled_into_the_spec() -> None:
    spec: dict[str, Any] = {"context_manager": {"type": "summarising", "params": {}}}
    fill_context_manager_defaults(spec)
    assert spec["context_manager"]["params"]["compaction"] == {
        "in_turn": "summarize",
        "threshold_ratio": 0.8,
        "keep_rounds": 2,
        "on_provider_overflow": "retry",
    }
    assert compaction_params({"spec": spec}) == spec["context_manager"]["params"]["compaction"]


# --- the assembler records and applies it ---------------------------------------


class _Recorder:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def emit(self, record: dict[str, Any]) -> None:
        self.records.append(record)


class _KeepTail(_Cm):
    def manage_history(self, past: list[dict[str, Any]], budget: int) -> list[dict[str, Any]]:
        _ = budget
        return list(past[-2:] if len(past) > 2 else past)


_MANIFEST = {
    "spec": {
        "context_manager": {
            "type": "stack",
            "params": {
                "trimmer": {"max_tokens": 1000, "reserve_tokens": 0, "safety_margin_ratio": 0},
                "compaction": {"in_turn": "summarize", "threshold_ratio": 0.5, "keep_rounds": 1},
            },
        }
    }
}


def _plugin(recorder: _Recorder) -> Any:
    from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin

    plugin = ContextAssemblerPlugin()
    plugin.agent = SimpleNamespace(recorder=recorder)
    return plugin


def _ctx(cm: Any, **fields: Any) -> Any:
    from mas.library.standard.lib.context.working_memory_store import WorkingMemoryStore
    from mas.library.standard.plugins.context.host import AutoCtxAssembler

    ctx = AutoCtxAssembler(last_user_text="now", **fields)
    ctx._assembly_cm, ctx._assembly_cm_manifest = cm, _MANIFEST
    ctx.working_memory = WorkingMemoryStore(messages=_round(1, 800) + _round(2, 800) + _round(3, 800))
    return ctx


async def test_the_assembler_sends_the_summary_and_records_the_fold(caplog) -> None:
    rec = _Recorder()
    ctx = _ctx(_KeepTail())
    with caplog.at_level("WARNING"):
        messages = await _plugin(rec).assemble_messages(ctx, manifest=_MANIFEST)
    assert sum("replaced by a summary" in r.getMessage() for r in caplog.records) == 1
    assert sum("Summary of 2 earlier tool round" in str(m.get("content")) for m in messages) == 1
    [event] = [r for r in rec.records if r["kind"] == "context_compaction"]
    assert event["scope"] == "turn" and event["summarized"] is True and event["reason"] == "threshold"


async def test_a_note_from_the_engine_and_a_history_fold_are_recorded() -> None:
    rec = _Recorder()
    ctx = _ctx(
        _KeepTail(),
        committed_messages=[{"role": "user" if i % 2 == 0 else "assistant", "content": "m"} for i in range(6)],
    )
    ctx.working_memory.messages.clear()
    ctx.compaction_notes.append({"reason": "overflow", "scope": "request", "token_scale": 1.5})
    await _plugin(rec).assemble_messages(ctx, manifest=_MANIFEST)
    assert [(r["reason"], r["scope"]) for r in rec.records] == [("overflow", "request"), ("threshold", "history")]
    assert ctx.compaction_notes == []


async def test_a_fold_of_stored_history_at_turn_end_is_recorded() -> None:
    rec = _Recorder()
    ctx = _ctx(
        _KeepTail(),
        committed_messages=[{"role": "user" if i % 2 == 0 else "assistant", "content": "m"} for i in range(6)],
    )
    await _plugin(rec).compact_committed_history(ctx, manifest=_MANIFEST)
    [event] = rec.records
    assert (event["scope"], event["rows_before"], event["rows_after"]) == ("history", 6, 2)


def test_without_a_recorder_a_compaction_is_logged_not_lost(caplog) -> None:
    import logging

    from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin

    with caplog.at_level(logging.INFO):
        ContextAssemblerPlugin()._emit_compaction(SimpleNamespace(), reason="threshold", scope="turn")
    assert any("context compaction" in r.getMessage() for r in caplog.records)


def test_too_few_rounds_and_a_ctx_that_cannot_hold_the_summary() -> None:
    class _Slots:
        __slots__ = ()

    out, report = _run(SimpleNamespace(in_turn_summary=None), _round(1), _Cm())  # one round: nothing older to fold
    assert report is None and len(out) == 2
    rows = _round(1) + _round(2)
    out, report = asyncio.run(
        compact_in_turn(_Slots(), rows, cm=_Cm(), params=PARAMS, budget_tokens=400, other_tokens=0)
    )
    assert report["summarized"] is True and out[1:] == _round(2)


async def test_summarize_rows_answers_none_without_a_summary() -> None:
    from mas.library.standard.plugins.context.conversation import SummarizingConversation

    async def ok(rows: list[dict[str, Any]]) -> str:
        return "digest"

    def empty(rows: list[dict[str, Any]]) -> str:
        return "  "

    def boom(rows: list[dict[str, Any]]) -> str:
        raise RuntimeError("down")

    assert await SummarizingConversation(summarize_fn=ok).summarize_rows([{"role": "user", "content": "x"}]) == "digest"
    assert await SummarizingConversation(summarize_fn=empty).summarize_rows([]) is None
    assert await SummarizingConversation(summarize_fn=boom).summarize_rows([]) is None
    assert await SummarizingConversation().summarize_rows([]) is None


def test_without_an_agent_recorder_the_event_goes_to_the_session_observability() -> None:
    from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin

    seen: list[tuple[str, dict[str, Any]]] = []
    observability = SimpleNamespace(record_session=lambda kind, **fields: seen.append((kind, fields)))
    ContextAssemblerPlugin()._emit_compaction(
        SimpleNamespace(observability=observability), reason="overflow", scope="request"
    )
    assert seen == [("context_compaction", {"reason": "overflow", "scope": "request"})]


def test_fewer_rounds_are_kept_when_the_newest_ones_alone_are_over_the_threshold() -> None:
    params = {**PARAMS, "keep_rounds": 2}
    rows = _round(1, 40) + _round(2, 2000) + _round(3, 2000)  # the two newest are ~1000 tokens, the budget 800
    ctx, cm = SimpleNamespace(in_turn_summary=None), _Cm()
    out, report = asyncio.run(compact_in_turn(ctx, rows, cm=cm, params=params, budget_tokens=800, other_tokens=0))
    assert out[1:] == _round(3, 2000) and report["summarized"] is True
    assert len(cm.calls[0]) == 4  # rounds 1 and 2 were summarized
