#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Archive in an object store — every chunk, not only spilled overflow.

Off unless the archive has an ``object_store`` (the library sets one only when ``mas_ctl.archive.enabled`` is true).
Then each leaf and summary is put as soon as it exists, as one JSON document under the sha256 of its bytes; the
archive keeps the key of each chunk (``keys``). RAM is a cache: folded leaves drop their in-memory payload after the
watermark. Shallow checkpoints reference the store; deep checkpoints hydrate the payloads.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from mas.library.standard.lib.context.archive.chunks import MessageChunk
from mas.runtime.contracts.object_store import ObjectStoreError, StoreFull, digest_of
from mas.runtime.spec.schema_defaults_generated import ARCHIVE_MEMORY_WATERMARK_BYTES

_log = logging.getLogger(__name__)

DEFAULT_MEMORY_WATERMARK_BYTES = ARCHIVE_MEMORY_WATERMARK_BYTES


def chunk_payload_bytes(chunk: Any) -> int:
    if not isinstance(chunk, MessageChunk):
        return len(str(getattr(chunk, "text", "") or "").encode())
    if not chunk.messages:
        return 0
    return len(json.dumps(chunk.messages, ensure_ascii=False, default=str).encode())


def store_payload_bytes(store: Any) -> int:
    return sum(chunk_payload_bytes(chunk) for chunk in store.chunks.values())


def _hot_message_ids(store: Any) -> set[str]:
    ids = getattr(store, "covering_message_ids", None)
    if callable(ids):
        return set(ids())
    covering = list(getattr(store, "order", ()))
    return {cid for cid in covering if isinstance(store.chunks.get(cid), MessageChunk)}


_CAP_WARNED: set[int] = set()

ON_OVERFLOW = ("trim", "error")


def persist_chunk(
    chunk: Any,
    objects: Any,
    keys: dict[str, str],
    *,
    max_bytes: int | None = None,
    on_refuse: Callable[[str, int, int], None] | None = None,
) -> bool:
    """Put one chunk document in *objects* and note its key in *keys*. Returns False when it could not be kept there.

    ``max_bytes`` caps what the store holds (``mas_ctl.archive.max_bytes``); ``None`` is no cap. A chunk that would
    take the store past it (or that the store itself refuses as full) is not put (False), so the caller keeps it in
    RAM; chunks already stored stay, and the first refusal logs one warning. Every refusal calls
    ``on_refuse(chunk_id, bytes_held, chunk_bytes)`` (it may raise :class:`ArchiveFull`).
    """
    cid = str(chunk.chunk_id)
    if cid in keys:
        return True  # a chunk is immutable: what is stored under its key is what it holds (a spill only drops RAM)
    data = json.dumps(chunk.to_dict(), ensure_ascii=False, default=str, sort_keys=True).encode("utf-8")
    key = digest_of(data)
    try:
        if max_bytes is not None and not objects.has(key):
            held = sum(info.size for info in objects.list())
            if held + len(data) > max_bytes:
                return _refused(objects, max_bytes, cid, held, len(data), on_refuse)
        objects.put(data, key)
    except StoreFull as full:
        return _refused(objects, max_bytes, cid, full.used, len(data), on_refuse)
    except ObjectStoreError as exc:
        _log.warning("archive persist skipped for %s: %s", cid, exc)
        return False
    keys[cid] = key
    return True


def _refused(
    objects: Any,
    max_bytes: int | None,
    chunk_id: str,
    held: int,
    size: int,
    on_refuse: Callable[[str, int, int], None] | None,
) -> bool:
    if on_refuse is not None:
        on_refuse(chunk_id, held, size)
    if id(objects) not in _CAP_WARNED:
        _CAP_WARNED.add(id(objects))
        _log.warning(
            "archive reached mas_ctl.archive.max_bytes=%s: later chunks are kept in memory only",
            max_bytes,
        )
    return False


def persist_store(
    store: Any,
    objects: Any,
    *,
    max_bytes: int | None = None,
    on_refuse: Callable[[str, int, int], None] | None = None,
) -> int:
    """Put every in-memory chunk that is not stored yet. Returns the number of chunks put."""
    written = 0
    for chunk in store.chunks.values():
        if persist_chunk(chunk, objects, store.payload_keys, max_bytes=max_bytes, on_refuse=on_refuse):
            written += 1
    return written


def spill_cold_payloads(
    store: Any,
    objects: Any,
    *,
    watermark: int = DEFAULT_MEMORY_WATERMARK_BYTES,
    max_bytes: int | None = None,
    on_refuse: Callable[[str, int, int], None] | None = None,
) -> int:
    """Drop folded message payloads from RAM until under ``watermark``.

    Chunks are already in the store when the archive has one. This only evicts the hot copy. Returns the number of
    chunks dropped from RAM. ``watermark <= 0`` means never evict.
    """
    if watermark <= 0:
        return 0
    total = store_payload_bytes(store)
    if total <= watermark:
        return 0

    hot = _hot_message_ids(store)
    spilled = 0
    for cid, chunk in list(store.chunks.items()):
        if total <= watermark:
            break
        if not isinstance(chunk, MessageChunk) or chunk.spilled or cid in hot:
            continue
        if not chunk.messages:
            continue
        nbytes = chunk_payload_bytes(chunk)
        if not persist_chunk(chunk, objects, store.payload_keys, max_bytes=max_bytes, on_refuse=on_refuse):
            continue
        chunk.messages = []
        chunk.spilled = True
        total -= nbytes
        spilled += 1
    return spilled


def load_chunk_payload(chunk: MessageChunk, objects: Any, keys: dict[str, str]) -> list[dict[str, Any]]:
    """Return messages, loading from the store when the leaf was spilled.

    Does not hydrate ``chunk.messages`` — inspect must not undo a spill.
    Accepts both a raw message list and a full chunk document in the store.
    """
    if chunk.messages:
        return list(chunk.messages)
    key = keys.get(str(chunk.chunk_id))
    if not chunk.spilled or objects is None or not key:
        return []
    try:
        raw = json.loads(objects.get(key).decode("utf-8"))
    except (ObjectStoreError, ValueError) as exc:
        _log.warning("archive load failed for %s: %s", chunk.chunk_id, exc)
        return []
    if isinstance(raw, dict):
        raw = raw.get("messages") or []
    return list(raw) if isinstance(raw, list) else []
