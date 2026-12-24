#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Letta core memory passes the memory conformance kit (with stand-ins for Letta's classes)."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest
from mas.testkit.contracts.memory import MemoryConformance, MemorySubject


class _Block:
    """The fields of ``letta.schemas.block.Block`` the wrapper uses."""

    def __init__(
        self, label: str, value: str = "", limit: int = 8000, description: Any = None, read_only: bool = False
    ):
        self.label, self.value, self.limit, self.description, self.read_only = (
            label,
            value,
            limit,
            description,
            read_only,
        )


class _BasicBlockMemory:
    def __init__(self, blocks: list[_Block]):
        self._blocks = list(blocks)

    def get_blocks(self) -> list[_Block]:
        return list(self._blocks)


def _wrapper() -> Any:
    """Import the wrapper with the stand-ins in place of ``letta``, and let it keep them."""
    fakes = {
        "letta": types.ModuleType("letta"),
        "letta.schemas": types.ModuleType("letta.schemas"),
        "letta.schemas.block": types.ModuleType("letta.schemas.block"),
        "letta.schemas.memory": types.ModuleType("letta.schemas.memory"),
    }
    fakes["letta.schemas.block"].Block = _Block
    fakes["letta.schemas.memory"].BasicBlockMemory = _BasicBlockMemory
    saved = {name: sys.modules.get(name) for name in fakes}
    sys.modules.update(fakes)
    try:
        from mas.library.memory_letta import letta_wrapper

        letta_wrapper._letta_block_cls = letta_wrapper._letta_memory_cls = None
        letta_wrapper._ensure_letta()
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return letta_wrapper


wrapper = _wrapper()


class TestLettaCoreMemory(MemoryConformance):
    plugin_class = wrapper.LettaCoreMemory

    def _subject(self) -> Any:
        # The contract passes the query as a dict; the kit's default passes keywords.
        def read(p: Any, search: str, limit: int | None = None) -> dict[str, Any]:
            return p.read_memory("semantic", {"search": search, **({} if limit is None else {"limit": limit})})

        return MemorySubject(self.make_plugin, "letta", read=read)


def test_recall_all_returns_every_block_whatever_the_query() -> None:
    memory = wrapper.LettaCoreMemory(
        blocks=[{"label": "a", "value": "one"}, {"label": "b", "value": "two"}], recall="all"
    )
    assert [i["key"] for i in memory.read_memory("semantic", {"search": "nothing like it"})["items"]] == ["a", "b"]
    assert [i["key"] for i in memory.read_memory("semantic", {"search": "x", "limit": 1})["items"]] == ["a"]


def test_search_returns_only_the_blocks_that_contain_the_query() -> None:
    memory = wrapper.LettaCoreMemory(blocks=[{"label": "a", "value": "one"}, {"label": "b", "value": "two"}])
    assert [i["key"] for i in memory.read_memory("semantic", {"search": "two"})["items"]] == ["b"]
    assert memory.read_memory("semantic", {"search": ""})["items"] == []


def test_a_read_only_block_and_a_value_over_the_limit_are_refused() -> None:
    memory = wrapper.LettaCoreMemory(blocks=[{"label": "ro", "value": "x", "read_only": True, "limit": 10}])
    assert memory.write_memory("semantic", {"key": "ro", "content": "y"})["status"] == "error"
    assert memory.write_memory("semantic", {"key": "new", "content": "z" * 9000})["status"] == "error"


def test_recall_is_checked() -> None:
    with pytest.raises(ValueError, match="recall"):
        wrapper.LettaCoreMemory(recall="everything")


def test_delete_removes_a_block_and_refuses_a_read_only_one() -> None:
    memory = wrapper.LettaCoreMemory(
        blocks=[{"label": "a", "value": "one"}, {"label": "ro", "value": "fixed", "read_only": True}]
    )
    assert memory.delete_memory("semantic", "a") == {"status": "ok", "key": "a", "deleted": True}
    assert [i["key"] for i in memory.read_memory("semantic", {"search": "fixed"})["items"]] == ["ro"]
    assert memory.delete_memory("semantic", "a")["deleted"] is False
    assert memory.delete_memory("semantic", "ro")["status"] == "error"
