#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Write the field tables of the manifest documents from the schemas, so a table cannot drift from its schema.

A document holds a block between two marks::

    <!-- schema-fields: runtime/fragments/llm-truncation.schema.yaml#/oneOf/1 -->
    ...the table, written by this script...
    <!-- /schema-fields -->

The mark names a schema file (relative to ``docs/schemas``) and a JSON pointer to an object schema in it. The table has
a row for each property: its type (or the values of an enum), whether it is required, its default and its description,
all from the schema. A property that is a ``$ref`` shows the file it refers to. The text of a description is what the
schema says, folded to one line: write it there, in plain words, and the document follows.

  python scripts/gen_field_tables.py          # rewrite the blocks
  python scripts/gen_field_tables.py --check  # exit 1 and name each block that differs
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMAS = _ROOT / "docs" / "schemas"
_DOCS = _ROOT / "docs"
BLOCK = re.compile(r"(<!-- schema-fields: (\S+) -->\n)(.*?)(<!-- /schema-fields -->)", re.S)


def _at(schema: Any, pointer: str) -> Any:
    node = schema
    for part in [p for p in pointer.split("/") if p]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def _type(rule: dict[str, Any]) -> str:
    if "$ref" in rule:
        return f"[`{Path(str(rule['$ref'])).name.removesuffix('.schema.yaml')}`]"
    if "enum" in rule:
        return " \\| ".join(f"`{v}`" for v in rule["enum"])
    if "const" in rule:
        return f"`{rule['const']}`"
    for key in ("oneOf", "anyOf"):
        if key in rule:
            return " \\| ".join(_type(alt) for alt in rule[key])
    kind = rule.get("type", "any")
    kinds = [str(k) for k in kind] if isinstance(kind, list) else [str(kind)]
    if kinds == ["array"] and isinstance(rule.get("items"), dict):
        return f"list of {_type(rule['items'])}"
    return " \\| ".join(f"`{k}`" for k in kinds)


def _default(rule: dict[str, Any]) -> str:
    return f"`{json.dumps(rule['default'])}`" if "default" in rule else ""


def _text(rule: dict[str, Any]) -> str:
    return " ".join(str(rule.get("description") or "").split()).replace("|", "\\|")


def table(schema: dict[str, Any]) -> str:
    """The rows of the properties of an object *schema*."""
    required = set(schema.get("required") or ())
    lines = [
        "| Field | Type | Required | Default | Description |",
        "|-------|------|----------|---------|-------------|",
    ]
    for name, rule in (schema.get("properties") or {}).items():
        lines.append(
            f"| `{name}` | {_type(rule)} | {'yes' if name in required else 'no'} | {_default(rule)} | {_text(rule)} |"
        )
    return "\n".join(lines) + "\n"


def _render(spec: str) -> str:
    path, _, pointer = spec.partition("#")
    schema = yaml.safe_load((_SCHEMAS / path).read_text(encoding="utf-8"))
    return table(_at(schema, pointer))


def documents() -> list[Path]:
    return sorted(p for p in _DOCS.rglob("*.md") if "<!-- schema-fields:" in p.read_text(encoding="utf-8"))


def generate() -> dict[Path, str]:
    """Every document that holds a block, by path, as it should be."""
    out: dict[Path, str] = {}
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        out[doc] = BLOCK.sub(lambda m: f"{m.group(1)}{_render(m.group(2))}{m.group(4)}", text)
    return out


def stale() -> list[Path]:
    return [p for p, text in generate().items() if p.read_text(encoding="utf-8") != text]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if a block is stale")
    args = parser.parse_args(argv)
    if args.check:
        out_of_date = stale()
        for path in out_of_date:
            print(f"stale: {path}", file=sys.stderr)
        return 1 if out_of_date else 0
    for path, text in generate().items():
        if path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
