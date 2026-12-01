#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""Semantic memory backed by one GoodMem space."""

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


class GoodMemMemoryProvider(MemoryProviderPlugin):
    """Read and write text memories, preserving MAS-Lab keys across sessions."""

    def __init__(self, *, url: str, space_id: str, api_key: dict[str, Any]) -> None:
        self.url = url
        self.space_id = UUID(space_id)
        self.api_key = parse_secret_ref(api_key, field="GoodMem api_key")

    @contextmanager
    def _client(self) -> Iterator[Goodmem]:
        try:
            from goodmem import Goodmem
        except ImportError as exc:
            raise ImportError("Install the goodmem extra of the standard library to use this backend.") from exc

        headers = reveal_headers_for(self.url, {"x-api-key": self.api_key}, what="GoodMem credential")
        with httpx.Client(base_url=self.url, headers=headers, timeout=30, **httpx_client_kwargs_for(self.url)) as http:
            yield Goodmem(http_client=http)

    def _memory_id(self, key: str | None) -> str | None:
        return str(uuid5(self.space_id, key)) if key else None

    def _existing_seeds(self, client: Goodmem, group: list[dict[str, Any]]) -> dict[str, Memory]:
        # Benchmark sessions replay the same profile. Avoid a separate conflict and GET per seed.
        ids = [mid for payload in group if (mid := self._memory_id(payload.get("key")))]
        if len(ids) < 2:
            return {}
        batch = client.memories.batch_get(memory_ids=ids, include_content=True)
        existing = {}
        for item in batch.results:
            if item.success and item.memory is not None:
                existing[item.memory.memory_id] = item.memory
            elif item.error is None or item.error.code != 5:  # gRPC NOT_FOUND
                raise RuntimeError(f"GoodMem could not read seed {item.memory_id}")
        return existing

    def _store(self, client: Goodmem, payload: dict[str, Any], existing: dict[str, Memory]) -> Memory:
        from goodmem.errors import ConflictError

        content = payload["content"]
        text = json.dumps(content) if isinstance(content, dict) else text_of(content)
        key = payload.get("key")
        metadata = dict(payload.get("metadata") or {})
        metadata["source"] = payload.get("source", "manual")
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
                # Another worker may have written this seed since the batch lookup.
                if memory_id is None:
                    raise
                memory = client.memories.get(id=memory_id, include_content=True)
        if memory.original_content != text.encode() or memory.metadata != metadata:
            raise ValueError(f"GoodMem seed {key!r} already exists with different content or metadata")
        return memory

    @staticmethod
    def _indexed(memory_id: str, status: str | None) -> bool:
        if status == "FAILED":
            raise RuntimeError(f"GoodMem failed to index memory {memory_id}")
        return status == "COMPLETED"

    def write_many(self, payloads: Iterable[dict[str, Any]]) -> list[str]:
        """Submit the seeds before waiting so GoodMem can index them together."""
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
        if memory_type != "semantic":
            raise ValueError("GoodMem supports semantic memory")
        (key,) = self.write_many([payload])
        return {"status": "ok", "key": key, "version": 1}

    def read_memory(self, memory_type: str, query: dict[str, Any]) -> dict[str, Any]:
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
        metadata_by_id = {
            memory.memory_id: memory.metadata or {} for event in events if (memory := event.memory_definition)
        }
        items = []
        for event in events:
            if status := event.status:
                details = status.details or {}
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
    """Resolve the explicit semantic backend. Other memory forms keep their existing behavior."""
    if isinstance(memory, Mapping) and memory.get("enabled", True):
        for layer in memory.get("types", []):
            if layer.get("name") == "semantic" and layer.get("backend") == "goodmem":
                return GoodMemMemoryProvider(**layer.get("params", {}))
    return None
