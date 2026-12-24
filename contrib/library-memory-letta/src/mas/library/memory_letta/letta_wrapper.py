#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Letta core memory as a MAS Lab memory backend (``letta:`` addresses).

Integration mode: **wrapper** — delegates to ``letta.schemas.block.Block``
and ``letta.schemas.memory.BasicBlockMemory`` from the upstream ``letta``
package.  The blocks are Letta's own objects; this adapter is the ``memory``
contract on top of them, so a Flavour binds it like any other memory::

    bind:
      memory:
        facts: {url: "letta:core", recall: all, blocks: [{label: human, value: "..."}]}

A block is a keyed item: its label is the key, its value the content.

* ``recall: search`` (the default) answers a read with the blocks that contain the query, the block whose value is
  the query first, as every memory does.
* ``recall: all`` answers every read with every block, whatever the query. That is Letta's own way: a block is always
  in the context, so the query does not select among them. `extensions.lab` uses it.

A write sets the value of the block named by ``key`` and creates the block when there is none (an unkeyed write gets
a key of its own). A value longer than the block's limit, and a write to a read-only block, are refused with an error
status.

Dependencies
------------
Requires the ``letta`` package, which pins ``opentelemetry-sdk==1.30.0`` and so cannot share an environment with
``google-adk`` (the skills library's ``all`` extra). Install this package into a dedicated venv::

    task install-lab LAB=labs/extensions.lab
"""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from mas.library.standard.plugins.memory.memory_provider_plugin import MemoryProviderPlugin
from mas.runtime.state.fields import PluginState, Stateful, state_field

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


@dataclass
class LettaCoreState(PluginState):
    """The blocks, their metadata and versions as one JSON text: read when a checkpoint is taken, put back by a load."""

    blocks_json: str = state_field("")
    plugin: Any = field(default=None, repr=False, compare=False)

    def before_snapshot(self) -> None:
        plugin = self.plugin
        blocks = [
            {
                "label": b.label,
                "value": b.value or "",
                "limit": b.limit,
                "description": getattr(b, "description", None),
                "read_only": bool(getattr(b, "read_only", False)),
            }
            for b in plugin._memory.get_blocks()
        ]
        self.blocks_json = json.dumps({"blocks": blocks, "meta": plugin._meta, "versions": plugin._versions})

    def after_restore(self) -> None:
        if not self.blocks_json:
            return
        plugin, saved = self.plugin, json.loads(self.blocks_json)
        plugin._memory = _letta_memory_cls(blocks=[_letta_block_cls(**b) for b in saved["blocks"]])
        plugin._meta, plugin._versions = saved["meta"], saved["versions"]


class LettaCoreMemory(MemoryProviderPlugin, Stateful):
    """Letta's ``BasicBlockMemory`` behind the ``memory`` contract.

    Parameters
    ----------
    blocks:
        Initial block definitions.  Each dict maps to a Letta ``Block``.
    recall:
        ``search`` (default) or ``all``: see the module docstring.
    limit:
        The size limit of a block this memory creates (characters).
    """

    USES = frozenset({"state.save", "state.restore"})  # its blocks join a checkpoint and come back from one

    def __init__(self, blocks: Optional[List[Dict[str, Any]]] = None, recall: str = "search", limit: int = 8000):
        super().__init__()
        self.state = LettaCoreState(plugin=self)
        if recall not in ("search", "all"):
            raise ValueError(f"recall must be 'search' or 'all', not {recall!r}")
        _ensure_letta()
        self._recall = recall
        self._limit = limit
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
        # what Letta's block does not hold: the metadata a write gave and the version of each key
        self._meta: Dict[str, Dict[str, Any]] = {}
        self._versions: Dict[str, int] = {}

    @classmethod
    def from_binding(cls, binding):
        return cls(**dict(binding.params))

    def _blocks(self) -> Dict[str, Any]:
        return {block.label: block for block in self._memory.get_blocks()}

    def read_memory(self, memory_type: str, query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        query = query or {}
        limit = query.get("limit")
        needle = str(query.get("search") or "").strip().casefold()
        blocks = list(self._blocks().values())
        if self._recall == "search":
            blocks = [b for b in blocks if needle and needle in (b.value or "").casefold()]
            # the block whose value is the query first, then the shorter (the closer) values
            blocks.sort(key=lambda b: ((b.value or "").casefold() != needle, len(b.value or "")))
        more = False
        if limit is not None:
            more = len(blocks) > max(int(limit), 0)
            blocks = blocks[: max(int(limit), 0)]
        items = [
            {
                "key": block.label,
                "content": f"{block.label}: {block.value or ''}",
                "metadata": {
                    **copy.deepcopy(self._meta.get(block.label, {})),
                    "chars_current": len(block.value or ""),
                    "chars_limit": block.limit,
                },
            }
            for block in blocks
        ]
        return {"status": "ok", "items": items, "count": len(items), "has_more": more}

    def delete_memory(self, memory_type: str, key: str) -> Dict[str, Any]:
        blocks = self._blocks()
        block = blocks.get(key)
        if block is None:
            return {"status": "ok", "key": key, "deleted": False}
        if block.read_only:
            return {"status": "error", "error": f"memory block {key!r} is read only"}
        self._memory = _letta_memory_cls(blocks=[b for label, b in blocks.items() if label != key])
        self._meta.pop(key, None)
        self._versions.pop(key, None)
        return {"status": "ok", "key": key, "deleted": True}

    def write_memory(self, memory_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        content = payload.get("content", "")
        text = json.dumps(content) if isinstance(content, (dict, list)) else ("" if content is None else str(content))
        blocks = self._blocks()
        label = str(payload.get("key") or "")
        if not label:
            n = len(blocks)
            while f"block-{n}" in blocks:
                n += 1
            label = f"block-{n}"
        block = blocks.get(label)
        if block is not None and block.read_only:
            return {"status": "error", "error": f"memory block {label!r} is read only"}
        limit = block.limit if block is not None else self._limit
        if len(text) > limit:
            return {"status": "error", "error": f"the content is {len(text)} characters; block {label!r} holds {limit}"}
        if block is not None:
            block.value = text
        else:
            new = _letta_block_cls(label=label, value=text, limit=self._limit)
            self._memory = _letta_memory_cls(blocks=[*blocks.values(), new])
        self._meta[label] = copy.deepcopy(payload.get("metadata") or {})
        self._versions[label] = self._versions.get(label, 0) + 1
        return {"status": "ok", "key": label, "version": self._versions[label]}
