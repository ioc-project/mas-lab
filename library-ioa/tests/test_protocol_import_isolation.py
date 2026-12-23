#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Each protocol subpackage imports only its own third-party packages."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "library_ioa" / "plugins"

_FOREIGN = {
    "github": {"mcp", "a2a", "http_index", "slim"},
    "http_index": {"mcp", "a2a", "github", "slim"},
}


def _plugin_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        for module in modules:
            names.add(module.split(".")[0])
            if module.startswith("library_ioa.plugins."):
                names.add(module.split(".")[2])
    return names


def test_protocol_packages_do_not_import_each_other() -> None:
    for proto, banned in _FOREIGN.items():
        folder = ROOT / proto
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.py"):
            names = _plugin_imports(path)
            overlap = names & banned
            assert not overlap, f"{path} imports {overlap}"


def test_library_ioa_init_imports_no_protocol() -> None:
    init = ROOT.parent / "__init__.py"
    text = init.read_text(encoding="utf-8") if init.is_file() else ""
    assert "mcp" not in text
    assert "github" not in text
    assert "http_index" not in text
