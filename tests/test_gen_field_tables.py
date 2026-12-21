#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""scripts/gen_field_tables.py: the field tables of the manifest documents are the schemas' own."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load():
    path = REPO_ROOT / "scripts" / "gen_field_tables.py"
    spec = importlib.util.spec_from_file_location("gen_field_tables", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_field_tables"] = module
    spec.loader.exec_module(module)
    return module


gen = _load()


def test_a_table_has_a_row_per_property_with_its_type_default_and_text() -> None:
    schema = {
        "required": ["kind"],
        "properties": {
            "kind": {"enum": ["a", "b"], "description": "Which\n  one."},
            "limit": {"type": ["integer", "null"], "default": None, "description": "a | b"},
            "flag": {"type": "boolean", "default": False},
            "peers": {"type": "array", "items": {"type": "string"}},
            "child": {"$ref": "./fragments/secret-ref.schema.yaml"},
        },
    }
    rows = gen.table(schema).splitlines()
    assert rows[2:] == [
        "| `kind` | `a` \\| `b` | yes |  | Which one. |",
        "| `limit` | `integer` \\| `null` | no | `null` | a \\| b |",
        "| `flag` | `boolean` | no | `false` |  |",
        "| `peers` | list of `string` | no |  |  |",
        "| `child` | [`secret-ref`] | no |  |  |",
    ]


def test_every_block_in_the_documents_is_current() -> None:
    assert gen.documents(), "no document holds a schema-fields block"
    assert [p.name for p in gen.stale()] == []


def test_a_block_that_drifts_is_found_and_rewritten(tmp_path: Path, monkeypatch) -> None:
    doc = tmp_path / "d.md"
    doc.write_text(
        "x\n<!-- schema-fields: runtime/fragments/llm-truncation.schema.yaml#/oneOf/1 -->\n"
        "old\n<!-- /schema-fields -->\ny\n"
    )
    monkeypatch.setattr(gen, "_DOCS", tmp_path)
    assert gen.stale() == [doc]
    assert gen.main([]) == 0
    assert gen.stale() == [] and "| `factor` |" in doc.read_text() and doc.read_text().endswith("y\n")
