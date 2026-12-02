#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory seeds — preload context before first turn (TLA M_mem + manifest parity)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from mas.runtime.driver.instance import RuntimeInstance

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MemorySeed:
    key: str
    content: str
    source: str = ""

    def as_payload(self) -> dict[str, str]:
        """Build a write payload, leaving an unspecified source to the backend."""
        payload = {"key": self.key, "content": self.content}
        if self.source:
            payload["source"] = self.source
        return payload


class MemorySeedLoader:
    @staticmethod
    def load_path(path: Path) -> list[MemorySeed]:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return MemorySeedLoader.load_data(raw)

    @staticmethod
    def load_data(raw: Any) -> list[MemorySeed]:
        if raw is None:
            return []
        if isinstance(raw, list):
            entries = raw
        elif isinstance(raw, dict):
            entries = raw.get("entries") or raw.get("seeds") or raw.get("spec", {}).get("entries", [])
        else:
            return []
        out: list[MemorySeed] = []
        for entry in entries:
            if isinstance(entry, dict):
                key = str(
                    entry.get("key")
                    or entry.get("id")
                    or entry.get("source")
                    or "seed"
                )
                content = str(entry.get("content") or entry.get("text") or "")
                if content:
                    out.append(MemorySeed(key=key, content=content, source=str(entry.get("source") or "")))
        return out


def seeds_from_manifest(manifest: dict) -> list[MemorySeed]:
    """Extract inline spec.memory_seed entries from a merged Agent manifest."""
    spec = manifest.get("spec") or {}
    raw = spec.get("memory_seed") or []
    if not isinstance(raw, list):
        return []
    return MemorySeedLoader.load_data(raw)


def apply_memory_seeds(instance: RuntimeInstance, seeds: list[MemorySeed]) -> None:
    """Inject seeds into ctx assembler — visible on next CTX assembly."""
    ctx = instance.driver.ctx
    if ctx is None:
        return
    if hasattr(ctx, "memory_seeds"):
        ctx.memory_seeds.extend([(s.key, s.content) for s in seeds])


def _check_seed_write(result: Any, subject: str) -> None:
    """Surface provider error responses during bootstrap."""
    if isinstance(result, dict) and result.get("status") == "error":
        detail = result.get("error") or result.get("message") or "provider reported an error"
        raise RuntimeError(f"Failed to index {subject}: {detail}")


def index_seeds_in_semantic_memory(
    seeds: list[MemorySeed],
    *,
    agent_id: str = "default",
    db_path: str | None = None,
    memory: Any = None,
) -> None:
    """Index memory_seed entries into the registered semantic memory plugin."""
    if not seeds:
        return
    from mas.runtime.registry import get_registry
    from mas.runtime.registry.semantic_memory import open_semantic_backend

    backend = open_semantic_backend(memory, agent_id=agent_id)
    if backend is not None:
        with backend as provider:
            payloads = (seed.as_payload() for seed in seeds)
            write_many = getattr(provider, "write_many", None)
            if callable(write_many):
                _check_seed_write(write_many(payloads), "memory seeds")
            else:
                for payload in payloads:
                    result = provider.write_memory("semantic", payload)
                    _check_seed_write(result, f"memory seed {payload['key']!r}")
        return

    try:
        mem_cls = get_registry().resolve_by_type("memory", "semantic")
        if mem_cls is None:
            logger.debug("semantic memory plugin is not registered — skipping seed indexing")
            return
        plugin_cls = mem_cls.load_class()
    except Exception:
        logger.debug("semantic memory plugin unavailable — skipping seed indexing", exc_info=True)
        return

    path_fn = getattr(plugin_cls, "default_store_path", None)
    resolved = db_path or (str(path_fn(agent_id)) if callable(path_fn) else "")
    mem = plugin_cls(db_path=resolved, context_inject=False)
    mem.agent_id = agent_id
    for seed in seeds:
        payload: dict[str, Any] = {
            "content": seed.content,
            "source": seed.key,
        }
        if seed.key:
            payload["key"] = seed.key
        mem.write_memory("semantic", payload)
    mem.close()
