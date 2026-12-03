#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""GoodMem semantic memory for MAS-Lab agents.

The seed loader and the agent's memory tools select the same space from the
agent manifest. GoodMem stores memories and chunks under UUIDs. The provider
preserves the seed key (here, `f004`) so a tool trace can identify the fact.

Example:
    provider = goodmem_from_config(manifest["spec"]["memory"])
    if provider is not None:
        provider.write_memory("semantic", {"key": "f004", "content": "Daily budget: $200"})
        matches = provider.read_memory("semantic", {"search": "daily budget", "limit": 3})
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

import httpx
from mas.runtime.contracts.content_types import text_of
from mas.runtime.secrets.ref import parse_secret_ref
from mas.runtime.secrets.transport import httpx_client_kwargs_for, reveal_headers_for

from .memory_provider_plugin import MemoryProviderPlugin

if TYPE_CHECKING:
    from goodmem import Goodmem
    from goodmem.models.memory import Memory


def _ordered_json(encoded: str | bytes) -> str:
    """Sort object fields recursively by their JSON field names."""
    return json.dumps(json.loads(encoded), sort_keys=True)


def _matches_seed_content(stored: bytes | None, text: str, *, is_object: bool) -> bool:
    """Compare text exactly and allow older JSON objects to have a different field order."""
    if stored == text.encode():
        return True
    if stored is None or not is_object:
        return False
    # Older writers serialized objects in insertion order. A prior seed with
    # the same key could also contain arbitrary text that cannot be parsed.
    try:
        return _ordered_json(stored) == text
    except ValueError:
        return False


class GoodMemMemoryProvider(MemoryProviderPlugin):
    """A synchronous semantic memory provider bound to one existing space.

    Request failures such as an HTTP 403 propagate as GoodMem SDK exceptions.
    GoodMem can also report a failure for an individual memory inside a
    successful batch or retrieval response. See the methods below for those errors.

    Attributes:
        url: Base URL of the GoodMem service.
        space_id: UUID used to scope reads, writes, and named seed IDs.
        api_key: Parsed MAS-Lab secret reference, resolved when opening a client.
    """

    def __init__(self, *, url: str, space_id: str, api_key: dict[str, Any]) -> None:
        """Configure access to an existing GoodMem space.

        Args:
            url: GoodMem service URL. Use HTTPS for remote services.
            space_id: UUID string of the space whose embedder will index the data.
            api_key: Manifest secret reference such as `{"secret": "goodmem"}`.

        Raises:
            ValueError: The space ID is invalid.
            SecretRefError: The credential is an invalid secret reference.
        """
        self.url = url
        self.space_id = UUID(space_id)
        self.api_key = parse_secret_ref(api_key, field="GoodMem api_key")

    @contextmanager
    def _client(self) -> Iterator[Goodmem]:
        """Open an operation-scoped SDK client using MAS-Lab's secret transport."""
        # SQLite-only installations can load the plugin registry without the GoodMem SDK.
        try:
            from goodmem import Goodmem
        except ImportError as exc:
            raise ImportError("Install the goodmem extra of the standard library to use this backend.") from exc

        headers = reveal_headers_for(self.url, {"x-api-key": self.api_key}, what="GoodMem credential")
        with httpx.Client(base_url=self.url, headers=headers, timeout=30, **httpx_client_kwargs_for(self.url)) as http:
            yield Goodmem(http_client=http)

    def _memory_id(self, key: str | None) -> str | None:
        """Derive a repeatable UUID within this space, or let GoodMem assign one."""
        return str(uuid5(self.space_id, key)) if key else None

    def _existing_seeds(self, client: Goodmem, group: list[dict[str, Any]]) -> dict[str, Memory]:
        """Fetch named seeds in bulk so a replay can verify their original content."""
        ids = [mid for payload in group if (mid := self._memory_id(payload.get("key")))]
        # For a single seed, create first and pay for a GET only on conflict.
        if len(ids) < 2:
            return {}
        batch = client.memories.batch_get(memory_ids=ids, include_content=True)
        existing = {}
        # Only gRPC NOT_FOUND (5) means the seed is missing. Treating a denied
        # read as a miss would trigger an unintended write.
        for item in batch.results:
            if item.success and item.memory is not None:
                existing[item.memory.memory_id] = item.memory
            elif item.error is None or item.error.code != 5:
                raise RuntimeError(f"GoodMem could not read seed {item.memory_id}")
        return existing

    def _store(self, client: Goodmem, payload: dict[str, Any], existing: dict[str, Memory]) -> Memory:
        """Create a memory or verify that an earlier write stored the same seed."""
        from goodmem.errors import ConflictError

        content = payload["content"]
        is_object = isinstance(content, dict)
        # JSON converts numeric dict keys to strings. Sort by the names readers
        # will actually see, including when a dict mixes numeric and string keys.
        text = _ordered_json(json.dumps(content)) if is_object else text_of(content)
        key = payload.get("key")
        metadata = dict(payload.get("metadata") or {})
        source = payload.get("source")
        metadata["source"] = "manual" if source in (None, "") else source
        if key:
            metadata["mas_key"] = key
        memory_id = self._memory_id(key)
        memory = existing.get(memory_id) if memory_id else None
        if memory is None:
            try:
                return client.memories.create(
                    space_id=str(self.space_id), memory_id=memory_id, original_content=text, metadata=metadata
                )
            except ConflictError:
                # A replay or concurrent writer can reach this ID first. Verify the
                # winner's content and metadata before accepting it as the same fact.
                if memory_id is None:
                    raise
                memory = client.memories.get(id=memory_id, include_content=True)
        stored_metadata = memory.metadata or {}
        # Earlier writes could persist an explicit null or empty source.
        if "source" in stored_metadata and stored_metadata["source"] in (None, ""):
            stored_metadata = {**stored_metadata, "source": "manual"}
        # Older seed loaders supplied the key as provenance for unsourced seeds.
        # Accept that value on replay only when the caller gives no provenance.
        if key and source in (None, "") and stored_metadata.get("source") == key:
            metadata["source"] = key
        if stored_metadata != metadata or not _matches_seed_content(memory.original_content, text, is_object=is_object):
            raise ValueError(f"GoodMem seed {key!r} already exists with different content or metadata")
        return memory

    @staticmethod
    def _indexed(memory_id: str, status: str | None) -> bool:
        """Return whether a memory is indexed, raising on a reported failure."""
        if status == "FAILED":
            raise RuntimeError(f"GoodMem failed to index memory {memory_id}")
        return status == "COMPLETED"

    def write_many(self, payloads: Iterable[dict[str, Any]]) -> list[str]:
        """Write memories and wait for GoodMem to finish indexing them.

        Earlier writes can persist if a later write or the indexing wait fails.
        Retrying a named seed reuses its ID and checks its content and metadata.
        JSON object field order is ignored. Text is compared byte for byte.
        Retrying an unkeyed write can create another memory.

        Args:
            payloads: Memory payloads in the format accepted by `write_memory`.

        Returns:
            Keys in input order. Unkeyed writes return their server-assigned UUIDs.

        Raises:
            ValueError: An existing named seed has different content or metadata.
            RuntimeError: A batch lookup fails for a seed or indexing reports failure.
            TimeoutError: Memories are still pending when the polling deadline expires.
        """
        seeds = list(payloads)
        keys = []
        with self._client() as client:
            pending = set()
            for start in range(0, len(seeds), 100):
                group = seeds[start : start + 100]
                existing = self._existing_seeds(client, group)
                for payload in group:
                    memory = self._store(client, payload, existing)
                    keys.append(payload.get("key") or memory.memory_id)
                    if not self._indexed(memory.memory_id, memory.processing_status):
                        pending.add(memory.memory_id)

            # Indexing is asynchronous. Submit the whole profile before starting
            # the two-minute polling window so seeds can be indexed together.
            deadline = monotonic() + 120
            while pending:
                if monotonic() >= deadline:
                    raise TimeoutError(f"{len(pending)} GoodMem memories are still indexing")
                sleep(0.5)
                # Bound each request regardless of how many seeds the agent declares.
                ids = list(pending)
                for start in range(0, len(ids), 100):
                    batch = client.memories.batch_get(memory_ids=ids[start : start + 100])
                    for item in batch.results:
                        if not item.success or item.memory is None:
                            raise RuntimeError(f"GoodMem could not read the indexing status for {item.memory_id}")
                        memory = item.memory
                        if self._indexed(memory.memory_id, memory.processing_status):
                            pending.discard(memory.memory_id)
        return keys

    def write_memory(self, memory_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Store one memory and wait until its indexing status is complete.

        Args:
            memory_type: Must be `"semantic"`.
            payload: Requires `content` (text, message parts, or a JSON-serializable
                dict). Message parts contribute their text. Optional fields are
                `key`, `metadata`, and `source`. A missing, null, or empty source
                defaults to `"manual"`. The top-level source and nonempty key take
                precedence over the corresponding metadata entries, `source` and `mas_key`.

        Returns:
            A write receipt with status `"ok"`, the supplied key or new memory
            UUID, and version 1. Replaying a matching seed returns the same receipt.

        Raises:
            ValueError: The memory type is unsupported or a named seed conflicts.
            RuntimeError: GoodMem reports an indexing failure or a failed status lookup.
            TimeoutError: Indexing is still pending at the polling deadline.
        """
        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        (key,) = self.write_many([payload])
        return {"status": "ok", "key": key, "version": 1}

    def read_memory(self, memory_type: str, query: dict[str, Any]) -> dict[str, Any]:
        """Search for relevant chunks in this provider's space.

        Args:
            memory_type: Must be `"semantic"`.
            query: `search` holds the query text. `limit` requests a number of
                chunks (default 6). Empty searches and nonpositive limits return
                an empty result without contacting GoodMem.

        Returns:
            A mapping with status `"ok"`, `items` in GoodMem's result order, and
            their `count`. Each item carries the parent memory's key (`mas_key` or
            the memory UUID), chunk text, and memory metadata with the relevance
            score. Multiple chunks can share a key. The adapter returns a single
            result set with `has_more=False`.

        Raises:
            ValueError: The type is unsupported or a chunk lacks its memory definition.
            RuntimeError: GoodMem reports a status other than inferred LLM
                capability or disabled summarization.
        """
        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        search = query.get("search", "")
        limit = query.get("limit", 6)
        if not search or limit <= 0:
            return {"status": "ok", "items": [], "count": 0, "has_more": False}
        with self._client() as client:
            events = client.memories.retrieve(
                message=search, space_ids=[str(self.space_id)], requested_size=limit, fetch_memory=True, stream=False
            )
        # A chunk can arrive before its parent memory definition. Collect the
        # definitions first so every hit can recover its seed key and provenance.
        metadata_by_id = {
            memory.memory_id: memory.metadata or {} for event in events if (memory := event.memory_definition)
        }
        items = []
        for event in events:
            if status := event.status:
                details = status.details or {}
                # Raw chunk search can succeed without a summarization model.
                # Surface other statuses so a search failure is visible to callers.
                if status.code == "LLM_CAPABILITY_INFERRED" or (
                    status.code == "FEATURE_DISABLED" and details.get("feature") == "summarization"
                ):
                    continue
                raise RuntimeError(f"GoodMem retrieval reported {status.code}")
            hit = event.retrieved_item.chunk if event.retrieved_item else None
            if hit:
                metadata = metadata_by_id.get(hit.chunk.memory_id)
                if metadata is None:
                    raise ValueError(f"GoodMem returned a chunk without its memory definition: {hit.chunk.memory_id}")
                items.append(
                    {
                        "key": metadata.get("mas_key", hit.chunk.memory_id),
                        "content": hit.chunk.chunk_text,
                        "metadata": {**metadata, "relevance_score": hit.relevance_score},
                    }
                )
        return {"status": "ok", "items": items, "count": len(items), "has_more": False}


def goodmem_from_config(memory: Any) -> GoodMemMemoryProvider | None:
    """Resolve the first semantic layer explicitly configured to use GoodMem.

    Args:
        memory: The agent's `spec.memory` value. A GoodMem layer supplies
            `url`, `space_id`, and `api_key` in its `params` mapping.

    Returns:
        The configured provider, or None if memory is disabled or no GoodMem
        semantic layer is specified. A caller can then use its default backend.

    Raises:
        TypeError: The selected layer has missing or unexpected constructor arguments.
        ValueError: Its space UUID or secret reference is invalid.
    """
    if isinstance(memory, Mapping) and memory.get("enabled", True):
        for layer in memory.get("types", []):
            if layer.get("name") == "semantic" and layer.get("backend") == "goodmem":
                return GoodMemMemoryProvider(**layer.get("params", {}))
    return None
