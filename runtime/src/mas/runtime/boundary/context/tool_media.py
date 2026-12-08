#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Media returned by a tool.

A tool that returns a dict may carry a ``media`` key: a list of
``{"media_type": "image/png", "data": "<base64>", "name": "board.png"}``. The runtime moves the bytes into
the host's media store and keeps only the parts (digest, type, name, size), as for a user turn. The model
sees the rest of the dict as text, and the media next to it. Image parts only (and PDF); the same capability
check as for user media applies.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from mas.runtime.contracts.content_types import MediaStore, ModalityNotSupported

TOOL_MEDIA_KEY = "media"
_PENDING = "_tool_media_pending"
MAX_TOOL_MEDIA_ITEMS = 8  # per tool result
MAX_TOOL_MEDIA_BYTES = 10 * 1024 * 1024  # per item, after decoding
_ALLOWED_TYPES = ("image/", "application/pdf")


def _is_media_item(item: Any) -> bool:
    return isinstance(item, dict) and isinstance(item.get("data"), str) and isinstance(item.get("media_type"), str)


def pop_tool_media(result: Any, media_store: MediaStore | None) -> tuple[Any, list[dict[str, Any]]]:
    """Split a tool return into (payload without ``media``, media parts written to the store).

    Only a ``media`` list of ``{media_type, data}`` items is taken. Any other value under that key is the tool's own
    data and stays in the result as it is, so a tool that happens to return a ``media`` field is not touched.
    """
    if not isinstance(result, dict) or TOOL_MEDIA_KEY not in result:
        return result, []
    items = result[TOOL_MEDIA_KEY]
    payload = {key: value for key, value in result.items() if key != TOOL_MEDIA_KEY}
    if items == []:
        return payload, []
    if not (isinstance(items, list) and all(_is_media_item(item) for item in items)):
        return result, []
    if len(items) > MAX_TOOL_MEDIA_ITEMS:
        raise ValueError(f"a tool result carries at most {MAX_TOOL_MEDIA_ITEMS} media items, not {len(items)}")
    if media_store is None:
        raise ModalityNotSupported("a tool returned media, but this host has no media store", modality="image")
    parts: list[dict[str, Any]] = []
    for item in items:
        media_type = item["media_type"]
        if not media_type.startswith(_ALLOWED_TYPES):
            raise ValueError(f"tool media of type {media_type!r} is not accepted: images and PDF only")
        try:
            data = base64.b64decode(item["data"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("`media` data is not valid base64") from exc
        if len(data) > MAX_TOOL_MEDIA_BYTES:
            raise ValueError(f"a tool media item is {len(data)} bytes, over the {MAX_TOOL_MEDIA_BYTES} limit")
        parts.append(media_store.put(data, media_type, str(item.get("name") or "tool-media")))
    return payload, parts


def stash_pending_tool_media(ctx: Any, call_id: str, parts: list[dict[str, Any]]) -> None:
    if not parts:
        return
    queue: list[tuple[str, list[dict[str, Any]]]] = getattr(ctx, _PENDING, None) or []
    setattr(ctx, _PENDING, queue)
    queue.append((str(call_id or ""), parts))


def take_pending_tool_media(ctx: Any, call_id: str) -> list[dict[str, Any]]:
    queue: list[tuple[str, list[dict[str, Any]]]] = getattr(ctx, _PENDING, None) or []
    cid = str(call_id or "")
    for index, (key, parts) in enumerate(queue):
        if key == cid:
            queue.pop(index)
            return parts
    if cid:
        for index, (key, parts) in enumerate(queue):
            if not key:
                queue.pop(index)
                return parts
    return []
