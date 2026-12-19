#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The semantic memory store keeps what was indexed under a key and finds it again by its words."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.plugins.memory.semantic_store import SemanticMemoryStore


def test_a_document_is_found_by_its_words_and_replaced_by_its_key(tmp_path: Path) -> None:
    store = SemanticMemoryStore(tmp_path / "memory" / "a.sqlite")
    try:
        store.index_document("k1", "refunds above one hundred need a manager")
        store.index_document("k2", "the weather is sunny")
        assert [k for k, _ in store.search("manager refunds")] == ["k1"]
        store.index_document("k1", "nothing about money")  # same key: the old text is gone
        assert store.search("refunds") == []
        assert store.search("a b") == []  # words too short to search for
    finally:
        store.close()
    store.close()  # closing twice is harmless
