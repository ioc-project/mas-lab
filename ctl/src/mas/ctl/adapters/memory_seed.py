#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Memory seeds: the facts a run starts from, written into a memory before the first turn.

A seed is a fixture for a memory, the way a tool fixture is for a tool: an experiment starts from a known state,
whatever the store. Seeds come from ``spec.memory_seed``, from ``--memory-seed`` and from a dataset item. They are
written once, through the ``memory`` contract, into the memory named by ``into`` (the only memory of the agent when
there is one). A backend never reads seeds and never knows a fact came from one; whether the prompt shows them is the
memory's own ``context`` setting.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class MemorySeed:
    key: str
    content: str
    source: str = ""
    into: str = ""

    def as_payload(self) -> dict[str, str]:
        """Build a write payload, leaving an unspecified source to the backend."""
        payload = {"key": self.key, "content": self.content}
        if self.source:
            payload["source"] = self.source
        return payload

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
                raw = entry.get("content") if entry.get("content") is not None else entry.get("text")
                content = "" if raw is None else str(raw)
                # No key: derive one from the content, so entries that share a source stay distinct facts and the
                # same fact written twice is one.
                key = str(
                    entry.get("key")
                    or entry.get("id")
                    or f"{entry.get('source') or 'seed'}-{hashlib.sha256(content.encode()).hexdigest()[:12]}"
                )
                if not content:
                    raise ValueError(f"memory seed {entry!r} has no `content` (or `text`)")
                out.append(
                    MemorySeed(
                        key=key,
                        content=content,
                        source=str(entry.get("source") or ""),
                        into=str(entry.get("into") or ""),
                    )
                )
            else:
                raise ValueError(f"memory seed {entry!r} is not an object with `content`")
        return out


def seeds_from_manifest(manifest: dict) -> list[MemorySeed]:
    """Extract inline spec.memory_seed entries from a merged Agent manifest."""
    spec = manifest.get("spec") or {}
    raw = spec.get("memory_seed") or []
    if not isinstance(raw, list):
        return []
    return MemorySeedLoader.load_data(raw)


def seed_memories(entries: Mapping[str, Any], seeds: list[MemorySeed]) -> None:
    """Write each seed into its memory. A failed write stops the run and names the seed.

    ``entries`` are the agent's parsed memories (``parse_memory``). A seed with no ``into`` goes to the agent's only
    memory; with several, it must say which.
    """
    if not seeds:
        return
    if not entries:
        raise ValueError(
            "memory seeds need a memory to go into: declare one under spec.memory (for example `memory: {facts: {}}`)"
        )
    from mas.library.standard.lib.memory.host import MemoryHost

    groups: dict[str, list[MemorySeed]] = {}
    for seed in seeds:
        target = seed.into or (next(iter(entries)) if len(entries) == 1 else "")
        if not target:
            raise ValueError(
                f"memory seed {seed.key!r} has no `into` and this agent has several memories: "
                f"{', '.join(sorted(entries))}"
            )
        if target not in entries:
            raise ValueError(f"memory seed {seed.key!r} goes into {target!r}, which is no memory of this agent")
        groups.setdefault(target, []).append(seed)
    host = MemoryHost(entries)
    try:
        for name, rows in groups.items():
            answer = host.write_many(name, [row.as_payload() for row in rows])
            if answer.get("status") == "error":
                raise RuntimeError(f"Failed to seed memory {name!r}: {answer.get('error') or 'the memory refused'}")
    finally:
        host.close()
