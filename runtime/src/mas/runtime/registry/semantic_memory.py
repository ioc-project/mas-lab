#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""Resolve a manifest's semantic memory backend through the plugin registry."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, closing, nullcontext
from typing import Any

from mas.runtime.contracts.memory_contract import MemoryContract
from mas.runtime.registry import get_registry


def open_semantic_backend(memory: Any, *, agent_id: str = "default") -> AbstractContextManager[MemoryContract] | None:
    """Open the first explicitly selected semantic backend for one operation.

    Return None for the traditional configuration so the caller can open the
    agent's SQLite store. A named third-party backend must be installed. Its
    constructor receives the manifest params, and its optional close method
    runs even when the operation raises.
    """
    if not isinstance(memory, Mapping) or not memory.get("enabled", True):
        return None
    for layer in memory.get("types", []):
        if layer.get("name") != "semantic":
            continue
        name = (layer.get("backend") or "").strip().lower()
        params = layer.get("params", {})
        is_sqlite = name in ("semantic", "mas.mem.semantic")
        if not name or name == "sqlite-vec" or (is_sqlite and not params):
            return None
        variant = get_registry().resolve_by_type("memory", name)
        if variant is None:
            # These pre-existing schema values historically selected the default store.
            if name in ("in-memory", "file", "redis", "remote_tool"):
                return None
            raise ValueError(f"Semantic memory backend {name!r} is not registered. Install its plugin library.")
        cls = variant.load_class()
        if is_sqlite:
            provider = cls.for_agent(agent_id, **params)
        else:
            provider = cls(**params)
        if callable(getattr(provider, "close", None)):
            return closing(provider)
        return nullcontext(provider)
    return None
