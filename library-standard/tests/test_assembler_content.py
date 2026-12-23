#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Assembler injects text around list content using ContentPart."""

from __future__ import annotations

from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin
from mas.runtime.contracts.context_contract import ContextPart, ContextPlacement


def test_inject_system_prepends_text_part_to_list_content():
    plugin = ContextAssemblerPlugin()
    messages = [{"role": "system", "content": [{"type": "text", "text": "old"}]}]
    parts = [ContextPart(content="injected", placement=ContextPlacement.SYSTEM_HEADER)]
    out = plugin._inject_system(messages, parts)
    content = out[0]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "injected" in content[0]["text"]
    assert content[-1] == {"type": "text", "text": "old"}


def test_on_pre_llm_call_skips_reinjection_when_system_list_already_assembled():
    import asyncio

    plugin = ContextAssemblerPlugin()
    plugin._always_reassemble = False
    marker = "<!-- ctx-assembled -->"
    messages = [{"role": "system", "content": [{"type": "text", "text": f"{marker}\nalready"}]}]
    out = asyncio.run(plugin.on_pre_llm_call({"messages": messages}))
    assert out["messages"][0]["content"][0]["text"].startswith(marker)


def test_inject_user_prepends_and_appends_text_parts():
    plugin = ContextAssemblerPlugin()
    messages = [{"role": "user", "content": [{"type": "text", "text": "body"}]}]
    prepend = [ContextPart(content="before", placement=ContextPlacement.USER_PREPEND)]
    append = [ContextPart(content="after", placement=ContextPlacement.USER_APPEND)]
    out = plugin._inject_user(messages, prepend, append)
    content = out[0]["content"]
    assert isinstance(content, list)
    assert content[0]["text"].endswith("before") or "before" in content[0]["text"]
    assert content[-1] == {"type": "text", "text": "after"}
    assert {"type": "text", "text": "body"} in content


def test_rows_the_context_manager_dropped_are_reported_on_every_assembly_of_the_session():
    import asyncio

    from mas.library.standard.plugins.context.host import AutoCtxAssembler

    history = []
    for n in range(1, 8):
        history += [
            {"role": "user", "content": f"question {n} " + "word " * 80},
            {"role": "assistant", "content": f"answer {n} " + "word " * 80},
        ]
    plugin = ContextAssemblerPlugin()
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=list(history))
    out = asyncio.run(plugin.assemble_messages(ctx, manifest={}, context_window=400, completion_tokens=50))
    shown = len([m for m in out if m["role"] != "system"]) - 1
    assert ctx.context_usage_trimmed.get("dropped_messages") == len(history) - shown
    ctx.context_usage_trimmed = {}
    out = asyncio.run(plugin.assemble_messages(ctx, manifest={}))
    shown = len([m for m in out if m["role"] != "system"]) - 1
    assert ctx.context_usage_trimmed.get("dropped_messages") == len(history) - shown


def test_context_plugin_parts_are_injected_in_placement_order():
    from types import SimpleNamespace

    from mas.library.standard.plugins.context.assembler import inject_context_plugins

    parts = [
        ContextPart(content="body", placement=ContextPlacement.SYSTEM_BODY, priority=1),
        ContextPart(content="head", placement=ContextPlacement.SYSTEM_HEADER, priority=1),
    ]
    ctx = SimpleNamespace(
        last_user_text="", plugin_collection=SimpleNamespace(collect_results=lambda name, **kw: parts)
    )
    out: list[str] = []
    inject_context_plugins(ctx, out)
    assert out == ["head", "body"]
