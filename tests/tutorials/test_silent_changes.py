#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MAS Lab never changes what an agent sees or does without saying so.

An outside review found two silent changes. Context was dropped to fit a 128k window the model never had.
A tool call cut at ``max_tokens`` was run with null arguments. The fallback window is a WARNING, once
per model, and the moment history is dropped is loud too.
"""

from __future__ import annotations

import logging
import shutil
from typing import Any

from fake_openai import FakeOpenAI, last_role, text
from tutorial_support import REPO_ROOT, run_cli

SAMPLES = REPO_ROOT / "library-samples"


def _trip(tmp_path):
    """A throwaway copy of the samples library: a run writes its traces beside the manifest."""
    dest = tmp_path / "library-samples"
    if not dest.exists():
        shutil.copytree(SAMPLES, dest, ignore=shutil.ignore_patterns("traces", "__pycache__", "tests", ".venv"))
    return str(dest / "apps" / "trip-planner" / "mas.yaml")


def _history(n: int) -> list[dict[str, Any]]:
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}-" + "x" * 300} for i in range(n)]


_TRIM_MANIFEST = {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000}}}}}


async def _assemble(ctx, model="m"):
    from mas.runtime.contracts.context_assembly import assemble_llm_messages

    return await assemble_llm_messages(ctx, manifest=_TRIM_MANIFEST, resolved_model=model)


def _trim_warnings(caplog):
    return [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "context trimmed" in r.getMessage()
    ]


async def test_trimming_context_warns_with_the_numbers_then_only_when_more_is_dropped(caplog):
    from mas.library.standard.plugins.context.host import AutoCtxAssembler

    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(60))
    with caplog.at_level(logging.DEBUG):
        first = await _assemble(ctx)
        dropped = ctx.context_usage_trimmed["dropped_messages"]
        await _assemble(ctx)  # same history, same drop: no second warning
        assert len(_trim_warnings(caplog)) == 1
        ctx.committed_messages = _history(70)
        await _assemble(ctx)  # more dropped than last said: one more
    warned = _trim_warnings(caplog)
    assert len(warned) == 2
    assert warned[0].startswith(f"context trimmed: dropped {dropped} message(s)")
    assert "window 4000" in warned[0]
    assert dropped > 0 and len(first) < 61


async def test_on_trim_error_fails_the_call_instead_of_dropping_history():
    import pytest
    from mas.library.standard.plugins.context.assembler import ContextTrimmedError
    from mas.library.standard.plugins.context.host import AutoCtxAssembler
    from mas.runtime.contracts.context_assembly import assemble_llm_messages

    strict = {
        "spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000, "on_trim": "error"}}}}
    }
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(60))
    with pytest.raises(ContextTrimmedError, match="on_trim"):
        await assemble_llm_messages(ctx, manifest=strict, resolved_model="m")
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(2))
    await assemble_llm_messages(ctx, manifest=strict, resolved_model="m")  # fits: no error


async def test_a_request_whose_newest_message_alone_does_not_fit_fails_in_every_mode():
    """One huge message, as a tool result read from a big file gives: nothing older is left to drop."""
    import pytest
    from mas.library.standard.plugins.context.assembler import ContextTrimmedError
    from mas.library.standard.plugins.context.host import AutoCtxAssembler
    from mas.runtime.contracts.context_assembly import assemble_llm_messages

    huge = "x" * 100_000  # about 25,000 tokens against a 4,000-token window
    strict = {
        "spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000, "on_trim": "error"}}}}
    }
    with pytest.raises(ContextTrimmedError, match="alone"):
        await assemble_llm_messages(
            AutoCtxAssembler(last_user_text=huge, committed_messages=[]), manifest=strict, resolved_model="m"
        )
    lax = {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000}}}}}
    with pytest.raises(ContextTrimmedError, match="alone"):
        await assemble_llm_messages(
            AutoCtxAssembler(last_user_text=huge, committed_messages=[]), manifest=lax, resolved_model="m"
        )


def _big_tool_history() -> list[dict[str, Any]]:
    call = {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
    return [
        {"role": "user", "content": "read the file"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 100_000},
    ]


async def test_a_tool_result_that_cannot_fit_fails_the_call_in_every_mode():
    import pytest
    from mas.library.standard.plugins.context.assembler import ContextTrimmedError
    from mas.library.standard.plugins.context.host import AutoCtxAssembler
    from mas.runtime.contracts.context_assembly import assemble_llm_messages

    for params in (
        {"max_tokens": 4000},
        {"max_tokens": 4000, "on_trim": "warn"},
        {"max_tokens": 4000, "on_trim": "error"},
    ):
        manifest = {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": params}}}}
        with pytest.raises(ContextTrimmedError, match="larger than the model's context window"):
            await assemble_llm_messages(
                AutoCtxAssembler(last_user_text="", committed_messages=_big_tool_history()),
                manifest=manifest,
                resolved_model="m",
            )


async def test_the_trim_is_recorded_with_the_context_event_and_not_kept_when_nothing_drops():
    from mas.library.standard.plugins.context.host import AutoCtxAssembler

    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(60))
    await _assemble(ctx)
    assert ctx.last_context_usage["trimmed"] == ctx.context_usage_trimmed
    assert ctx.last_context_usage["trimmed"]["dropped_messages"] > 0
    ctx.committed_messages = _history(2)
    await _assemble(ctx)
    assert ctx.last_context_usage["trimmed"] == {}  # a later assembly that drops nothing reports nothing
    assert ctx.context_usage_trimmed == {}


async def test_the_budget_is_divided_by_the_models_token_scale():
    """Tokens of this model are twice the estimate: the same history no longer fits and the report says why."""
    from mas.library.standard.plugins.context.host import AutoCtxAssembler

    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=_history(6))
    await _assemble(ctx)
    assert ctx.context_usage_trimmed == {}  # fits at scale 1
    ctx.token_scales["m"] = 4.0
    await _assemble(ctx, model="other")  # the scale belongs to a model: another model is not scaled
    assert ctx.context_usage_trimmed == {}
    await _assemble(ctx)
    assert ctx.context_usage_trimmed["dropped_messages"] > 0
    assert ctx.context_usage_trimmed["token_scale"] == 4.0


def _cut_call(*names):
    return {
        "role": "assistant",
        "content": None,
        "finish_reason": "length",
        "tool_calls": [
            {
                "id": f"c{i}",
                "type": "function",
                "function": {"name": n, "arguments": '{"task": "Pl' if i == len(names) - 1 else "{}"},
            }
            for i, n in enumerate(names)
        ],
    }


def _run_cut(tmp_path, cut):
    seen_tool_results = []

    def script(body):
        if last_role(body) == "tool":
            seen_tool_results.append(body["messages"][-1]["content"])
            return text("done")
        return cut

    with FakeOpenAI(script) as fake:
        r = run_cli(
            ["mas-ctl", "run-mas", _trip(tmp_path), "-q", "Plan a trip"],
            cwd=tmp_path,
            timeout=120,
            extra_env=fake.env(),
        )
    return seen_tool_results, (r.stdout + r.stderr)


def test_a_tool_call_cut_at_max_tokens_is_not_run(tmp_path):
    """The reply ends at the token limit inside a tool call: the call is not dispatched."""
    results, out = _run_cut(tmp_path, _cut_call("delegate_to_schedule_agent"))
    assert not results, f"the cut tool call was run: {results}"
    assert "truncated inside a tool call" in out
    assert "none of the 1 tool call(s)" in out


def test_when_the_last_of_several_tool_calls_is_cut_none_runs(tmp_path):
    """The complete calls of a cut reply are dropped too: one may depend on the cut one."""
    results, out = _run_cut(tmp_path, _cut_call("delegate_to_schedule_agent", "delegate_to_schedule_agent"))
    assert not results, f"a tool call of a cut reply was run: {results}"
    assert "none of the 2 tool call(s)" in out


async def _cut_reply(action):
    from types import SimpleNamespace

    from mas.library.standard.lib.llm.output_limits import OutputLimits, TruncationPolicy
    from mas.library.standard.plugins.engine.live import LiveLlmEngine

    async def chat(messages, **_):
        return {"role": "assistant", "finish_reason": "length", "tool_calls": [{"id": "c"}], "usage": {}}

    engine = SimpleNamespace(
        output_limits=OutputLimits(max_tokens=100, truncation=TruncationPolicy(action=action, retries=0)),
        _achat_completion=chat,
        _admit_internal_llm=lambda: None,
        model="m",
    )
    return await LiveLlmEngine._acomplete_with_truncation_policy(engine, [{"role": "user", "content": "q"}], tools=None)


async def test_the_cut_call_error_says_what_to_do_for_the_policy_in_force():
    import pytest
    from mas.library.standard.plugins.engine.live import TruncatedCompletionError

    for action, hint in (("warn", "set on_truncation: escalate"), ("error", "set on_truncation: escalate")):
        with pytest.raises(TruncatedCompletionError, match=hint):
            await _cut_reply(action)
    with pytest.raises(TruncatedCompletionError, match="retries are used up") as exc:
        await _cut_reply("escalate")
    assert "set on_truncation" not in str(exc.value)
    message, _ = await _cut_reply("ignore")  # the old behaviour, asked for by name
    assert message["tool_calls"]


async def test_a_message_cap_that_drops_history_warns_once_per_agent_session(caplog):
    from mas.library.standard.plugins.context.conversation import StackConversation

    history = _history(10)
    conversation = StackConversation(max_messages=4)
    with caplog.at_level(logging.DEBUG):
        kept = conversation.manage_history(history, 0)
        conversation.manage_history(history, 0)
    assert len(kept) < len(history)
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warned == [
        "StackConversation: max_messages=4 dropped the oldest 6 message(s), keeping the last 4 "
        "(whole user turns); raise max_messages to keep more history"
    ]


def test_the_provider_token_count_corrects_the_estimate_per_model():
    from types import SimpleNamespace

    from mas.library.standard.plugins.engine.live import LiveLlmEngine

    ctx = SimpleNamespace(token_scales={})
    engine = SimpleNamespace(ctx=ctx, model="m")
    messages = [{"role": "user", "content": "x" * 400}]
    LiveLlmEngine._calibrate_token_estimate(engine, {"prompt_tokens": 400}, messages, None)
    assert 3.0 < ctx.token_scales["m"] < 4.0  # real tokens are about four times the estimate here
    LiveLlmEngine._calibrate_token_estimate(engine, {}, messages, None)  # no usage: unchanged
    assert 3.0 < ctx.token_scales["m"] < 4.0
    LiveLlmEngine._calibrate_token_estimate(engine, {"prompt_tokens": 10**6}, messages, None)
    assert ctx.token_scales["m"] == 4.0  # clamped
    assert list(ctx.token_scales) == ["m"]


def test_a_provider_overflow_error_raises_the_token_scale_for_the_next_assembly():
    from types import SimpleNamespace

    from mas.library.standard.plugins.engine.live import LiveLlmEngine

    ctx = SimpleNamespace(token_scales={})
    engine = SimpleNamespace(ctx=ctx, model="m")
    messages = [{"role": "user", "content": "x" * 400}]
    error = RuntimeError("maximum context length is 1000 tokens, your prompt contains at least 900 tokens")
    LiveLlmEngine._learn_from_overflow(engine, error, messages, None)
    assert 8.0 > ctx.token_scales["m"] >= 4.0  # 900 real over ~100 estimated, clamped to 4.0
    ctx.token_scales["m"] = 1.0
    LiveLlmEngine._learn_from_overflow(engine, RuntimeError("prompt is too long"), messages, None)
    assert ctx.token_scales["m"] == 1.1  # no count in the error: 10% more headroom


def test_on_provider_overflow_fail_turns_the_retry_off():
    from types import SimpleNamespace

    from mas.library.standard.plugins.engine.live import LiveLlmEngine

    def mode(manifest):
        return LiveLlmEngine._retries_on_overflow(SimpleNamespace(manifest=manifest))

    assert mode({}) is True and mode(None) is True
    assert mode({"spec": {"context_manager": {"params": {"compaction": {"on_provider_overflow": "retry"}}}}}) is True
    assert mode({"spec": {"context_manager": {"params": {"compaction": {"on_provider_overflow": "fail"}}}}}) is False
