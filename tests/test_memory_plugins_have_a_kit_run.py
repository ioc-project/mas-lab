#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every memory plugin the repository declares (core libraries and ``contrib/``) has a run of the memory kit.

A plugin whose ``library.yaml`` row is ``type: memory`` must be named by a test that subclasses ``MemoryConformance``,
so a new backend cannot ship without passing the invariants. Add the test next to the plugin, in its package.
"""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".venv", "node_modules", ".git", "site"}


def _files(pattern: str) -> list[Path]:
    return [p for p in ROOT.rglob(pattern) if not SKIP & set(p.relative_to(ROOT).parts)]


def _memory_classes() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in _files("library.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for row in data.get("plugins") or []:
            if row.get("type") == "memory":
                found[row["class"]] = path.relative_to(ROOT)
    return found


def _kit_runs() -> set[str]:
    """Names used in a class that subclasses ``MemoryConformance``: the plugin it runs the kit on."""
    names: set[str] = set()
    for path in [*_files("test_*.py")]:
        text = path.read_text(encoding="utf-8")
        if "MemoryConformance" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ClassDef) and any(
                getattr(base, "id", getattr(base, "attr", "")) == "MemoryConformance" for base in node.bases
            ):
                names |= {
                    n.id if isinstance(n, ast.Name) else n.attr
                    for n in ast.walk(node)
                    if isinstance(n, (ast.Name, ast.Attribute))
                }
    return names


def test_the_guard_sees_the_memory_plugins_it_is_meant_to_guard() -> None:
    classes = set(_memory_classes())
    assert {"SemanticMemoryPlugin", "GoodMemMemoryProvider", "LettaCoreMemory"} <= classes


def test_every_memory_plugin_has_a_kit_run() -> None:
    runs = _kit_runs()
    missing = {cls: str(path) for cls, path in _memory_classes().items() if cls not in runs}
    assert not missing, f"memory plugins with no MemoryConformance test: {missing}"
