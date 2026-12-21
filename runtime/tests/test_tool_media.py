#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A tool can return media: it goes to the media store and reaches the model next to the tool's text."""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.lib.context.working_memory_store import WorkingMemoryStore
from mas.runtime.contracts.content_types import MediaStore, ModalityNotSupported, check_messages_modalities, media_parts
from mas.runtime.driver.executors.tool import format_tool_result

_PNG = b"\x89PNG\r\n\x1a\n-fake-"


class _Store(MediaStore):
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put(self, data: bytes, media_type: str, name: str) -> dict[str, Any]:
        digest = hashlib.sha256(data).hexdigest()
        self.blobs[digest] = data
        return {"type": "image", "media_type": media_type, "sha256": digest, "name": name, "bytes": len(data)}

    def get(self, sha256: str) -> bytes:
        return self.blobs[sha256]


def _result() -> dict[str, Any]:
    return {
        "done": False,
        "media": [{"media_type": "image/png", "name": "board.png", "data": base64.b64encode(_PNG).decode()}],
    }


def test_media_leaves_the_text_and_is_stored():
    store, ctx = _Store(), SimpleNamespace()
    text = format_tool_result(_result(), ctx=ctx, call_id="c1", media_store=store)
    assert "media" not in text and '"done": false' in text
    assert list(store.blobs.values()) == [_PNG]


def test_the_media_reaches_the_tool_message_as_parts():
    store, ctx = _Store(), SimpleNamespace()
    text = format_tool_result(_result(), ctx=ctx, call_id="call_5", media_store=store)
    memory = WorkingMemoryStore()
    memory.record_assistant_tool_call(call_id="call_5", tool_name="plancraft-act", arguments={})
    assert memory.project_tool_result(cid=1, content=text, ctx=ctx) == "call_5"
    content = memory.messages[-1]["content"]
    assert content[0] == {"type": "text", "text": text}
    assert [p["media_type"] for p in media_parts(content)] == ["image/png"]


def test_a_tool_without_media_is_unchanged():
    ctx = SimpleNamespace()
    assert format_tool_result({"a": 1}, ctx=ctx, call_id="c").startswith("{")
    memory = WorkingMemoryStore()
    memory.record_assistant_tool_call(call_id="call_1", tool_name="t", arguments={})
    memory.project_tool_result(cid=1, content="plain", ctx=ctx)
    assert memory.messages[-1]["content"] == "plain"


def test_no_media_store_is_refused():
    with pytest.raises(ModalityNotSupported):
        format_tool_result(_result(), ctx=SimpleNamespace(), call_id="c", media_store=None)


def test_bad_media_is_an_error():
    with pytest.raises(ValueError, match="base64"):
        format_tool_result({"media": [{"media_type": "image/png", "data": "!!"}]}, media_store=_Store())


def test_a_media_field_that_is_not_a_list_of_media_is_the_tools_own_data():
    store = _Store()
    for value in ("x", ["a", "b"], [{"title": "Alien"}], {"media_type": "image/png"}):
        text = format_tool_result({"media": value, "n": 1}, ctx=SimpleNamespace(), call_id="c", media_store=store)
        assert '"media"' in text
    assert not store.blobs
    assert "media" not in format_tool_result({"media": [], "n": 1}, media_store=store)


def test_only_images_and_pdf_are_accepted():
    data = base64.b64encode(_PNG).decode()
    for media_type in ("image/png", "image/jpeg", "application/pdf"):
        format_tool_result({"media": [{"media_type": media_type, "data": data}]}, media_store=_Store())
    for media_type in ("text/html", "video/mp4", "application/octet-stream"):
        with pytest.raises(ValueError, match="images and PDF only"):
            format_tool_result({"media": [{"media_type": media_type, "data": data}]}, media_store=_Store())


def test_the_size_and_the_number_of_items_are_bounded(monkeypatch):
    from mas.runtime.driver.executors import tool_media

    data = base64.b64encode(_PNG).decode()
    monkeypatch.setattr(tool_media, "MAX_TOOL_MEDIA_BYTES", len(_PNG) - 1)
    with pytest.raises(ValueError, match="limit"):
        format_tool_result({"media": [{"media_type": "image/png", "data": data}]}, media_store=_Store())
    monkeypatch.setattr(tool_media, "MAX_TOOL_MEDIA_BYTES", 10 * 1024 * 1024)
    many = [{"media_type": "image/png", "data": data}] * (tool_media.MAX_TOOL_MEDIA_ITEMS + 1)
    with pytest.raises(ValueError, match="at most"):
        format_tool_result({"media": many}, media_store=_Store())


def test_the_capability_check_accepts_media_on_tool_results_only():
    part = {"type": "image", "media_type": "image/png", "sha256": "a" * 64, "name": "x", "bytes": 1}
    check_messages_modalities(
        "gpt-4o", [{"role": "tool", "tool_call_id": "1", "content": [{"type": "text", "text": "t"}, part]}]
    )
    with pytest.raises(ModalityNotSupported):
        check_messages_modalities("gpt-4o", [{"role": "assistant", "content": [part]}])
