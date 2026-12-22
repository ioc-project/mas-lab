#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The assembled payload is the request's own copy: editing it leaves the committed history as it was."""

from __future__ import annotations

import copy

from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin
from mas.library.standard.plugins.context.host import AutoCtxAssembler


async def test_editing_the_payload_does_not_edit_the_committed_history() -> None:
    # Kills: a payload that holds the committed history's own message objects.
    history = [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r1"},
        {"role": "assistant", "content": "a1"},
    ]
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=copy.deepcopy(history))
    payload = await ContextAssemblerPlugin().assemble_messages(ctx, manifest={})
    for message in payload:
        message["content"] = "TAMPERED"
        for call in message.get("tool_calls") or []:
            call["id"] = "TAMPERED"
    assert ctx.committed_messages == history


async def test_assembly_notes_its_model_and_survives_a_context_that_cannot_hold_it() -> None:
    # Kills: an assembly that crashes when the context has no `assembly_model` slot, or never records it.
    ctx = AutoCtxAssembler(last_user_text="now")
    await ContextAssemblerPlugin().assemble_messages(ctx, manifest={}, resolved_model="m", context_window=9000)
    assert ctx.assembly_model == {
        "resolved_model": "m",
        "context_window_override": 9000,
        "completion_tokens_override": None,
    }

    class _Frozen(AutoCtxAssembler):
        def __setattr__(self, name, value):
            if name == "assembly_model" and self.__dict__.get("_locked"):
                raise AttributeError(name)
            super().__setattr__(name, value)

    frozen = _Frozen(last_user_text="now")
    frozen.__dict__["_locked"] = True
    payload = await ContextAssemblerPlugin().assemble_messages(frozen, manifest={})
    assert payload[-1]["content"] == "now"
