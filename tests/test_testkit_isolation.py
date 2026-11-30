#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Architecture guard: test support lives in ``testkit/`` and no published package reaches it.

* No ``src`` tree of a package other than the testkit imports ``mas.testkit`` or depends on ``mas-lab-testkit``.
* No ``src`` tree holds a ``testing`` or ``mocks`` package: test support is not shipped inside a runtime package.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = sorted(
    p.parent for p in ROOT.glob("**/pyproject.toml") if (p.parent / "src").is_dir() and "node_modules" not in p.parts
)
PUBLISHED = [p for p in PACKAGES if p.name != "testkit"]


def _modules(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_packages_found():
    assert ROOT / "runtime" in PUBLISHED and ROOT / "testkit" in PACKAGES


def test_no_published_src_imports_the_testkit():
    offenders = []
    for pkg in PUBLISHED:
        for path in (pkg / "src").rglob("*.py"):
            if any(
                m == "mas.testkit" or m.startswith("mas.testkit.") for m in _modules(ast.parse(path.read_text("utf-8")))
            ):
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"published code imports the testkit: {offenders}"


def test_no_published_package_depends_on_the_testkit():
    offenders = []
    for pkg in PUBLISHED:
        project = tomllib.loads((pkg / "pyproject.toml").read_text("utf-8")).get("project", {})
        deps = list(project.get("dependencies", []))
        for extra in project.get("optional-dependencies", {}).values():
            deps.extend(extra)
        if any(d.replace("_", "-").lower().startswith("mas-lab-testkit") for d in deps):
            offenders.append(pkg.name)
    assert not offenders, f"a published package depends on mas-lab-testkit: {offenders}"


def test_no_src_tree_holds_test_support():
    found = [
        str(p.relative_to(ROOT))
        for pkg in PACKAGES
        for p in (pkg / "src").rglob("*")
        if p.is_dir() and p.name in {"testing", "mocks"} and "mas/testkit" not in p.as_posix()
    ]
    assert not found, f"test support inside a src tree: {found}"


def test_no_test_modules_in_src_trees():
    found = [
        str(p.relative_to(ROOT))
        for pkg in PACKAGES
        for p in (pkg / "src").rglob("*.py")
        if (p.name.startswith("test_") or p.name == "conftest.py") and "mas/testkit" not in p.as_posix()
    ]
    assert not found, f"test modules inside a src tree: {found}"
