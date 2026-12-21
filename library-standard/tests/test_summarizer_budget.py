#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``max_input_tokens`` of the llm summarizer: opt-in, newest kept, never over the budget."""

from __future__ import annotations

import asyncio

import pytest
from mas.library.standard.plugins.context.summarizer import LlmSummarizer
from mas.runtime.contracts.content_types import estimate_prompt_tokens


class _Engine:
    model = "m"

    def __init__(self) -> None:
        self.prompts: list[list[dict]] = []

    async def asummarize_messages(self, prompt, **_kw):
        self.prompts.append(prompt)
        return "summary"


def _run(budget, messages):
    plugin = LlmSummarizer(max_input_tokens=budget)
    engine = _Engine()
    plugin.bind_engine(engine)
    return asyncio.run(plugin.summarize(messages)), engine


def _history(n=40):
    return [{"role": "user", "content": f"MSG-{i}- " + "word " * 40} for i in range(n)]


def test_unset_budget_sends_everything() -> None:
    _, engine = _run(None, _history())
    assert "MSG-0-" in engine.prompts[0][1]["content"] and "left out" not in engine.prompts[0][1]["content"]


def test_over_budget_keeps_the_newest_and_says_so() -> None:
    got, engine = _run(600, _history())
    sent = engine.prompts[0]
    assert got == "summary"
    assert estimate_prompt_tokens(sent) <= 600
    assert "MSG-39-" in sent[1]["content"] and "MSG-0-" not in sent[1]["content"]
    assert "earlier message(s) left out" in sent[1]["content"]


def test_a_history_within_the_budget_is_whole() -> None:
    _, engine = _run(100000, _history(3))
    assert "left out" not in engine.prompts[0][1]["content"] and "MSG-0-" in engine.prompts[0][1]["content"]


def test_one_message_over_the_budget_is_cut_to_its_end() -> None:
    _, engine = _run(300, [{"role": "user", "content": "a" * 5000 + "TAIL"}])
    sent = engine.prompts[0]
    assert estimate_prompt_tokens(sent) <= 300 and sent[1]["content"].endswith("TAIL")


def test_no_room_drops_without_a_model_call() -> None:
    got, engine = _run(5, _history())
    assert got is None and not engine.prompts


@pytest.mark.parametrize("bad", [0, -1, True, 2.5, "9"])
def test_a_bad_budget_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="max_input_tokens"):
        LlmSummarizer(max_input_tokens=bad)


# --- unset: the cap comes from the summary model's window --------------------------------------------------------


class _Known(_Engine):
    model = "gpt-4o-mini"


def _run_model(messages, **kw):
    plugin = LlmSummarizer(**kw)
    engine = _Known()
    plugin.bind_engine(engine)
    return asyncio.run(plugin.summarize(messages)), engine


def test_a_known_model_gives_a_cap_below_its_window() -> None:
    from mas.library.standard.lib.llm.model_data import known_context_window
    from mas.library.standard.plugins.context.summarizer import derived_input_tokens

    window = known_context_window("gpt-4o-mini")
    cap = derived_input_tokens("gpt-4o-mini")
    assert window and cap and 0 < cap < window


@pytest.mark.parametrize("name", [None, "", "any", "default", "no-such-model-xyz"])
def test_an_unknown_model_gets_no_cap(name) -> None:
    from mas.library.standard.plugins.context.summarizer import derived_input_tokens

    assert derived_input_tokens(name) is None


def test_the_derived_cap_trims_a_history_over_the_models_window(monkeypatch) -> None:
    monkeypatch.setattr("mas.library.standard.plugins.context.summarizer.derived_input_tokens", lambda model: 700)
    _, engine = _run_model(_history())
    sent = engine.prompts[0]
    assert estimate_prompt_tokens(sent) <= 700
    assert "MSG-39-" in sent[1]["content"] and "MSG-0-" not in sent[1]["content"] and "left out" in sent[1]["content"]


def test_a_history_within_the_derived_cap_is_sent_whole() -> None:
    _, engine = _run_model(_history(10))
    assert "MSG-0-" in engine.prompts[0][1]["content"] and "left out" not in engine.prompts[0][1]["content"]


def test_an_explicit_cap_wins_over_the_derived_one(monkeypatch) -> None:
    monkeypatch.setattr("mas.library.standard.plugins.context.summarizer.derived_input_tokens", lambda model: 100000)
    _, engine = _run_model(_history(), max_input_tokens=700)
    assert estimate_prompt_tokens(engine.prompts[0]) <= 700


# --- no limit decision is silent --------------------------------------------------------------------------------


def test_a_trim_leaves_an_event_and_is_reported_once() -> None:
    plugin = LlmSummarizer(max_input_tokens=700)
    plugin.bind_engine(_Engine())
    asyncio.run(plugin.summarize(_history()))
    (event,) = plugin.pop_limit_events()
    assert event["limit"] == "summary_input_tokens" and event["source"] == "explicit"
    assert event["limit_value"] == 700 and event["action"] == "trim" and event["left_out"] > 0
    assert event["estimated_tokens"] > 700
    assert plugin.pop_limit_events() == []


def test_a_history_that_fits_leaves_no_event() -> None:
    plugin = LlmSummarizer(max_input_tokens=100000)
    plugin.bind_engine(_Engine())
    asyncio.run(plugin.summarize(_history(3)))
    assert plugin.pop_limit_events() == []


def test_a_budget_with_no_room_leaves_a_drop_event() -> None:
    plugin = LlmSummarizer(max_input_tokens=1)
    plugin.bind_engine(_Engine())
    assert asyncio.run(plugin.summarize(_history())) is None
    (event,) = plugin.pop_limit_events()
    assert event["action"] == "drop" and event["left_out"] == 40


def test_an_unknown_model_says_once_that_it_has_no_cap() -> None:
    plugin = LlmSummarizer()
    plugin.bind_engine(_Engine())  # model "m" is not in the catalog
    asyncio.run(plugin.summarize(_history()))
    asyncio.run(plugin.summarize(_history()))
    (event,) = plugin.pop_limit_events()
    assert event["action"] == "no_cap_unknown_model" and event["limit_value"] is None and event["model"] == "m"


def test_a_derived_trim_names_its_source(monkeypatch) -> None:
    monkeypatch.setattr("mas.library.standard.plugins.context.summarizer.derived_input_tokens", lambda model: 700)
    plugin = LlmSummarizer()
    plugin.bind_engine(_Known())
    asyncio.run(plugin.summarize(_history()))
    (event,) = plugin.pop_limit_events()
    assert event["source"] == "derived" and event["limit_value"] == 700 and event["action"] == "trim"


def test_on_overflow_error_raises_with_the_numbers_instead_of_trimming() -> None:
    from mas.library.standard.plugins.context.summarizer import SummaryInputOverflow

    plugin = LlmSummarizer(max_input_tokens=700, on_overflow="error")
    engine = _Engine()
    plugin.bind_engine(engine)
    with pytest.raises(SummaryInputOverflow, match=r"over its input limit of 700"):
        asyncio.run(plugin.summarize(_history()))
    assert engine.prompts == [] and plugin.pop_limit_events() == []
    asyncio.run(plugin.summarize(_history(3)))  # a history that fits is still summarized
    assert len(engine.prompts) == 1


def test_a_derived_overflow_error_names_the_model_window(monkeypatch) -> None:
    from mas.library.standard.plugins.context.summarizer import SummaryInputOverflow

    monkeypatch.setattr("mas.library.standard.plugins.context.summarizer.derived_input_tokens", lambda model: 700)
    plugin = LlmSummarizer(on_overflow="error")
    plugin.bind_engine(_Known())
    with pytest.raises(SummaryInputOverflow, match=r"derived, model gpt-4o-mini, window 128000"):
        asyncio.run(plugin.summarize(_history()))


def test_on_overflow_is_checked() -> None:
    for bad in ("ignore", "", None, True):
        with pytest.raises(ValueError, match="on_overflow"):
            LlmSummarizer(on_overflow=bad)  # type: ignore[arg-type]


def test_the_context_manager_does_not_swallow_an_overflow_error() -> None:
    from mas.library.standard.plugins.context.conversation import SummarizingConversation

    plugin = LlmSummarizer(max_input_tokens=700, on_overflow="error")
    plugin.bind_engine(_Engine())
    cm = SummarizingConversation(keep_turns=1, summary_threshold=10)
    cm.bind_summarizer(plugin)
    past = [
        m
        for i in range(30)
        for m in ({"role": "user", "content": f"q{i} " + "w " * 80}, {"role": "assistant", "content": "a"})
    ]
    with pytest.raises(Exception, match="input limit"):
        asyncio.run(cm.manage_history(past, 0))


def test_the_context_manager_hands_over_the_summarizers_events() -> None:
    from mas.library.standard.plugins.context.conversation import SummarizingConversation

    plugin = LlmSummarizer(max_input_tokens=700)
    plugin.bind_engine(_Engine())
    cm = SummarizingConversation(keep_turns=1, summary_threshold=10)
    cm.bind_summarizer(plugin)
    past = [
        m
        for i in range(30)
        for m in ({"role": "user", "content": f"q{i} " + "w " * 80}, {"role": "assistant", "content": "a"})
    ]
    asyncio.run(cm.manage_history(past, 0))
    events = cm.pop_limit_events()
    assert events and events[0]["action"] == "trim" and cm.pop_limit_events() == []


def test_the_assembler_emits_each_limit_decision_as_an_event(caplog) -> None:
    from types import SimpleNamespace

    from mas.library.standard.lib.context.archive.store import ConversationChunkStore
    from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin

    class Rec:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def emit(self, event) -> None:
            self.events.append(event)

    class Source:
        def pop_limit_events(self):
            return [{"limit": "summary_input_tokens", "action": "trim", "limit_value": 700}]

    store = ConversationChunkStore()
    store.limit_events.append({"limit": "archive_max_bytes", "action": "kept_in_memory"})
    plugin = ContextAssemblerPlugin.__new__(ContextAssemblerPlugin)
    plugin.agent = SimpleNamespace(recorder=Rec())
    plugin.agent_id = "a1"
    plugin._emit_limit_events(None, Source(), store)
    sent = plugin.agent.recorder.events
    assert [e["limit"] for e in sent] == ["summary_input_tokens", "archive_max_bytes"]
    assert all(e["kind"] == "limit_applied" and e["agent_id"] == "a1" and e["timestamp"] for e in sent)
    assert store.pop_limit_events() == []
    # with no recorder the decision is logged, not lost
    store.limit_events.append({"limit": "archive_max_bytes", "action": "kept_in_memory"})
    plugin.agent = SimpleNamespace(recorder=None)
    with caplog.at_level("WARNING"):
        plugin._emit_limit_events(None, store)
    assert "limit applied" in caplog.text
    # the engine path has no agent: the decision goes to the session's observability
    store.limit_events.append({"limit": "archive_max_bytes", "action": "kept_in_memory"})
    seen: list[tuple] = []
    ctx = SimpleNamespace(observability=SimpleNamespace(record_session=lambda kind, **f: seen.append((kind, f))))
    plugin._emit_limit_events(ctx, store)
    assert seen == [("limit_applied", {"limit": "archive_max_bytes", "action": "kept_in_memory"})]


# --- every drop is visible: no engine, an empty answer, a failed call, no summarizer ------------------------------


def _long_past(n=30):
    return [
        m
        for i in range(n)
        for m in ({"role": "user", "content": f"q{i} " + "w " * 80}, {"role": "assistant", "content": "a"})
    ]


def test_no_engine_leaves_an_event_every_time_it_drops() -> None:
    plugin = LlmSummarizer()
    for _ in range(2):
        assert asyncio.run(plugin.summarize(_history())) is None
    events = plugin.pop_limit_events()
    assert [(e["limit"], e["action"], e["reason"]) for e in events] == [
        ("summary_unavailable", "drop", "no engine")
    ] * 2


def test_no_engine_with_on_overflow_error_raises() -> None:
    from mas.library.standard.plugins.context.summarizer import SummaryUnavailable

    plugin = LlmSummarizer(on_overflow="error")
    with pytest.raises(SummaryUnavailable, match="no engine"):
        asyncio.run(plugin.summarize(_history()))
    assert plugin.pop_limit_events() == []


def test_an_empty_answer_leaves_an_event_or_raises() -> None:
    from mas.library.standard.plugins.context.summarizer import SummaryUnavailable

    class Empty(_Engine):
        async def asummarize_messages(self, prompt, **_kw):
            return "  "

    plugin = LlmSummarizer()
    plugin.bind_engine(Empty())
    assert asyncio.run(plugin.summarize(_history(3))) is None
    (event,) = [e for e in plugin.pop_limit_events() if e["limit"] == "summary_unavailable"]
    assert event["action"] == "drop" and "no summary text" in event["reason"]
    strict = LlmSummarizer(on_overflow="error")
    strict.bind_engine(Empty())
    with pytest.raises(SummaryUnavailable, match="no summary text"):
        asyncio.run(strict.summarize(_history(3)))


def _cm(summarizer):
    from mas.library.standard.plugins.context.conversation import SummarizingConversation

    cm = SummarizingConversation(keep_turns=1, summary_threshold=10)
    cm.bind_summarizer(summarizer)
    return cm


def test_the_manager_records_a_drop_when_no_summarizer_is_bound() -> None:
    cm = _cm(None)
    asyncio.run(cm.manage_history(_long_past(), 0))
    (event,) = cm.pop_limit_events()
    assert event["limit"] == "summary_unavailable" and event["action"] == "drop"
    assert event["reason"] == "no summarizer is bound" and event["dropped_exchanges"] > 0


def test_the_manager_records_a_configured_drop_summarizer() -> None:
    from mas.library.standard.plugins.context.summarizer import DropSummarizer

    cm = _cm(DropSummarizer())
    asyncio.run(cm.manage_history(_long_past(), 0))
    (event,) = cm.pop_limit_events()
    assert event["action"] == "drop" and "drop summarizer is configured" in event["reason"]


def test_the_manager_records_a_failed_summary_call_and_error_mode_raises() -> None:
    from mas.library.standard.plugins.context.summarizer import SummaryUnavailable

    class Boom(_Engine):
        async def asummarize_messages(self, prompt, **_kw):
            raise RuntimeError("provider down")

    plugin = LlmSummarizer()
    plugin.bind_engine(Boom())
    cm = _cm(plugin)
    asyncio.run(cm.manage_history(_long_past(), 0))
    (event,) = [e for e in cm.pop_limit_events() if e["limit"] == "summary_unavailable"]
    assert event["action"] == "kept_verbatim" and "provider down" in event["reason"]
    strict = LlmSummarizer(on_overflow="error")
    strict.bind_engine(Boom())
    with pytest.raises(SummaryUnavailable, match="provider down"):
        asyncio.run(_cm(strict).manage_history(_long_past(), 0))


def test_the_manager_records_what_it_dropped_when_the_summarizer_has_no_engine() -> None:
    cm = _cm(LlmSummarizer())
    asyncio.run(cm.manage_history(_long_past(), 0))
    reasons = sorted(e["reason"] for e in cm.pop_limit_events() if e["limit"] == "summary_unavailable")
    assert reasons == ["no engine", "the summarizer returned no text"]


def test_compaction_after_a_turn_commit_emits_its_events_at_once() -> None:
    import asyncio as aio
    from types import SimpleNamespace

    from mas.library.standard.plugins.context import assembler as asm

    class Rec:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def emit(self, event) -> None:
            self.events.append(event)

    class Store:
        def pop_limit_events(self):
            return [{"limit": "archive_max_bytes", "action": "kept_in_memory"}]

    plugin = asm.ContextAssemblerPlugin.__new__(asm.ContextAssemblerPlugin)
    plugin.agent = SimpleNamespace(recorder=Rec())
    plugin.agent_id = "a1"
    plugin._manifest = {}
    ctx = SimpleNamespace(conversation_chunks=Store())

    async def noop(*_a, **_k):
        return None

    class CM:
        def pop_limit_events(self):
            return []

    orig = (asm.compact_request_view, asm.cached_context_manager)
    asm.compact_request_view, asm.cached_context_manager = noop, lambda *_a, **_k: CM()
    try:
        aio.run(plugin.compact_committed_history(ctx))
    finally:
        asm.compact_request_view, asm.cached_context_manager = orig
    (event,) = plugin.agent.recorder.events
    assert event["kind"] == "limit_applied" and event["limit"] == "archive_max_bytes"


def test_compaction_emits_its_events_even_when_it_stops_on_an_error() -> None:
    import asyncio as aio
    from types import SimpleNamespace

    from mas.library.standard.plugins.context import assembler as asm
    from mas.library.standard.plugins.context.summarizer import SummaryUnavailable

    class Rec:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def emit(self, event) -> None:
            self.events.append(event)

    class Store:
        def pop_limit_events(self):
            return [{"limit": "archive_max_bytes", "action": "kept_in_memory"}]

    plugin = asm.ContextAssemblerPlugin.__new__(asm.ContextAssemblerPlugin)
    plugin.agent = SimpleNamespace(recorder=Rec())
    plugin.agent_id = "a1"
    plugin._manifest = {}

    async def stop(*_a, **_k):
        raise SummaryUnavailable("no summary: x")

    orig = (asm.compact_request_view, asm.cached_context_manager)
    asm.compact_request_view, asm.cached_context_manager = stop, lambda *_a, **_k: SimpleNamespace()
    try:
        with pytest.raises(SummaryUnavailable):
            aio.run(plugin.compact_committed_history(SimpleNamespace(conversation_chunks=Store())))
    finally:
        asm.compact_request_view, asm.cached_context_manager = orig
    assert len(plugin.agent.recorder.events) == 1


def test_a_chunk_refused_at_the_turn_commit_is_emitted_by_the_compaction_that_follows(tmp_path) -> None:
    from types import SimpleNamespace

    from mas.library.standard.lib.context.archive.store import ConversationChunkStore
    from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
    from mas.library.standard.plugins.context import assembler as asm

    class Rec:
        def __init__(self) -> None:
            self.events: list[dict] = []

        def emit(self, event) -> None:
            self.events.append(event)

    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), max_bytes=1)
    store.append_turn([{"role": "user", "content": "hello " * 50}])  # the commit: the cap refuses the chunk
    assert store.limit_events, "the cap refused nothing"
    plugin = asm.ContextAssemblerPlugin.__new__(asm.ContextAssemblerPlugin)
    plugin.agent = SimpleNamespace(recorder=Rec())
    plugin.agent_id = "a1"
    plugin._manifest = {}

    async def noop(*_a, **_k):
        return None

    orig = (asm.compact_request_view, asm.cached_context_manager)
    asm.compact_request_view, asm.cached_context_manager = noop, lambda *_a, **_k: SimpleNamespace()
    try:
        asyncio.run(plugin.compact_committed_history(SimpleNamespace(conversation_chunks=store)))
    finally:
        asm.compact_request_view, asm.cached_context_manager = orig
    (event,) = plugin.agent.recorder.events
    assert event["limit"] == "archive_max_bytes" and event["action"] == "kept_in_memory"
    assert store.pop_limit_events() == []
