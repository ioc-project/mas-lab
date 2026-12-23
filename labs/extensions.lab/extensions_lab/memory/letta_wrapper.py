#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Letta core memory as a MAS Lab memory backend (``letta:`` addresses).

Integration mode: **wrapper** — delegates to ``letta.schemas.block.Block``
and ``letta.schemas.memory.BasicBlockMemory`` from the upstream ``letta``
package.  All block operations are performed by Letta's own code; this
adapter is the ``memory`` contract on top of it, so a Flavour binds it like
any other memory::

    bind:
      memory:
        facts: {url: "letta:core", blocks: [{label: human, value: "..."}]}

A read returns every block as one item (a block is always in context, so the
query does not select among them). A write sets the value of the block named
by ``key``.

Dependencies
------------
Requires the ``letta`` package (see ``labs/extensions.lab/README.md``).
It is not a ``mas-lab`` extra — install it into the lab's own venv::

    task install-lab LAB=labs/extensions.lab
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from mas.library.standard.plugins.memory.memory_provider_plugin import MemoryProviderPlugin

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lazy imports to avoid hard dependency
# ---------------------------------------------------------------------------
_letta_block_cls = None
_letta_memory_cls = None


def _ensure_letta():
    """Lazy import letta Block and BasicBlockMemory."""
    global _letta_block_cls, _letta_memory_cls
    if _letta_block_cls is not None:
        return
    try:
        from letta.schemas.block import Block
        from letta.schemas.memory import BasicBlockMemory

        _letta_block_cls = Block
        _letta_memory_cls = BasicBlockMemory
    except ImportError as exc:
        raise ImportError(
            "letta is required for LettaCoreMemory. Install with: task install-lab LAB=labs/extensions.lab"
        ) from exc


class LettaCoreMemory(MemoryProviderPlugin):
    """Letta's ``BasicBlockMemory`` behind the ``memory`` contract.

    Parameters
    ----------
    blocks:
        Initial block definitions.  Each dict maps to a Letta ``Block``.
    """

    def __init__(self, blocks: Optional[List[Dict[str, Any]]] = None):
        super().__init__()
        _ensure_letta()
        block_objs = [
            _letta_block_cls(
                label=bdef["label"],
                value=bdef.get("value", ""),
                limit=bdef.get("limit", 8000),
                description=bdef.get("description"),
                read_only=bdef.get("read_only", False),
            )
            for bdef in (blocks or [])
        ]
        if not block_objs:
            block_objs = [
                _letta_block_cls(label="persona", value="", limit=8000),
                _letta_block_cls(label="human", value="", limit=8000),
            ]
        self._memory = _letta_memory_cls(blocks=block_objs)

    @classmethod
    def from_binding(cls, binding):
        return cls(**dict(binding.params))

    def read_memory(self, memory_type: str, query: Optional[Dict[str, Any]] = None, **_: Any) -> Dict[str, Any]:
        limit = (query or {}).get("limit")
        items = [
            {
                "key": block.label or "unnamed",
                "content": f"{block.label}: {block.value or ''}",
                "metadata": {"chars_current": len(block.value or ""), "chars_limit": block.limit},
            }
            for block in self._memory.get_blocks()
        ]
        if limit is not None:
            items = items[: int(limit)]
        return {"status": "ok", "items": items, "count": len(items), "has_more": False}

    def write_memory(self, memory_type: str, payload: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        label = str(payload.get("key") or "")
        block = self._memory.get_block(label) if label else None
        if block is None:
            labels = [b.label for b in self._memory.get_blocks()]
            return {"status": "error", "error": f"no memory block {label!r}; the blocks are {labels}"}
        if block.read_only:
            return {"status": "error", "error": f"memory block {label!r} is read only"}
        block.value = str(payload.get("content") or "")
        return {"status": "ok", "key": label}
