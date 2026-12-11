#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Choose which of the testkit's own tests a change can affect.

Prints ``run=true|false`` and ``tests=<paths>`` lines for GitHub Actions ``GITHUB_OUTPUT``. Everything runs on main,
on a release tag, on a manual run, and on a change to the testkit's core (its machinery, shared data, shared test
helpers, the runtime, packaging or this workflow). A change to a contract, mock or machine of the kit runs the tests
that name the kit and those of every kit whose contract imports it, directly or not (a shared helper such as ``base``
reaches them all); a change to a catalogue entry runs the tests that name its kit. A change to library or lab
source or packaging runs all of them, as the kit tests build real plugins; any other file runs none. Deleted files
count. The paths that start this workflow (``.github/workflows/plugin-certificates.yml``) are the ones this script
reacts to; ``tests/test_ci_testkit_tests.py`` checks the two lists agree.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_paths  # noqa: E402

REPO_ROOT = ci_paths.REPO_ROOT
TESTS_DIR = "testkit/tests"
SRC = "testkit/src/mas/testkit/"
ALL = TESTS_DIR
CATALOG_DIRS = (f"{SRC}catalog/contracts.d/",)
# Changes outside the testkit that can move a kit's verdict.
CORE_PREFIXES = ("runtime/", "ctl/", ".github/workflows/plugin-certificates.yml", ".github/actions/")
CORE_EXACT = frozenset(
    {"pyproject.toml", "uv.lock", "Taskfile.yml", "scripts/ci_testkit_tests.py", "scripts/ci_paths.py"}
)
PLUGIN_SOURCE = re.compile(r"^(library-[^/]+|lab/components/[^/]+)/(src/|pyproject\.toml$)")
# The modules that belong to the kits that import them: a change to one runs the tests of every kit that reaches it.
KIT_MODULE_DIRS = ("contracts", "mocks", "machines")


def kit_of(path: str) -> str | None:
    """The kit a changed file belongs to (``contracts/<kit>.py`` or a catalogue entry), else ``None``."""
    for prefix in (f"{SRC}contracts/", *CATALOG_DIRS):
        if path.startswith(prefix):
            return Path(path).stem
    return None


def _module_path(module: str) -> str | None:
    """The repo path of a ``mas.testkit`` module, if it is one of the kit's own (a file or a package)."""
    parts = module.split(".")
    if parts[:2] != ["mas", "testkit"] or len(parts) < 3:
        return None
    rel = "/".join(parts[2:])
    for candidate in (f"{SRC}{rel}.py", f"{SRC}{rel}/__init__.py"):
        if (REPO_ROOT / candidate).is_file():
            return candidate
    return None


def import_graph() -> dict[str, set[str]]:
    """``{module path: the kit module paths it imports}`` for the contracts, mocks and machines, from the source (a
    lazy import inside a function counts)."""
    graph: dict[str, set[str]] = {}
    for folder in KIT_MODULE_DIRS:
        for file in sorted((REPO_ROOT / SRC / folder).glob("*.py")):
            rel = file.relative_to(REPO_ROOT).as_posix()
            found: set[str] = set()
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    found.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    found.add(node.module)
                    found.update(f"{node.module}.{a.name}" for a in node.names)
            graph[rel] = {m for module in found if (m := _module_path(module)) and m != rel}
    return graph


def dependants(path: str, graph: dict[str, set[str]]) -> set[str]:
    """The modules that import ``path``, directly or through others (the reverse closure of the import graph)."""
    found: set[str] = set()
    todo = [path]
    while todo:
        current = todo.pop()
        for module, imports in graph.items():
            if current in imports and module not in found:
                found.add(module)
                todo.append(module)
    return found


def kits_affected_by(path: str, graph: dict[str, set[str]]) -> tuple[str | None, set[str]] | None:
    """``(own kit, the kits of the contracts that import it, however indirectly)`` for a change to a file of the kit: a
    shared helper such as ``base`` or ``skill_world`` reaches all its users. ``None`` when the change names no kit
    (a package ``__init__``, or a module nothing imports)."""
    if path.endswith("/__init__.py"):
        return None
    users = {Path(m).stem for m in dependants(path, graph) if m.startswith(f"{SRC}contracts/")} - {"__init__"}
    own = kit_of(path)
    return (own, users) if own or users else None


def tests_for_kit(kit: str, test_files: dict[str, str]) -> list[str]:
    """The test files that name the kit (by file name or by a word in the text)."""
    word = re.compile(rf"\b{re.escape(kit)}\b")
    return sorted(name for name, text in test_files.items() if kit in Path(name).stem or word.search(text))


def select(
    paths: list[str],
    *,
    event: str,
    ref: str,
    test_files: dict[str, str],
    graph: dict[str, set[str]] | None = None,
) -> list[str]:
    """The paths to give pytest: ``[ALL]`` for everything, ``[]`` for none. ``graph`` is the import graph of the kit's
    modules (:func:`import_graph`, read from the source when not given)."""
    if event in {"push", "workflow_dispatch", "schedule"} or ref == "refs/heads/main" or ref.startswith("refs/tags/"):
        return [ALL]
    chosen: set[str] = set()
    for path in paths:
        if path.startswith(CORE_PREFIXES) or path in CORE_EXACT:
            return [ALL]
        if path.startswith(f"{TESTS_DIR}/"):
            if path in test_files and path.rsplit("/", 1)[-1].startswith("test_"):
                chosen.add(path)
                continue
            return [ALL]  # a shared helper of the tests
        if path.startswith(SRC):
            if graph is None:
                graph = import_graph()
            in_kit_modules = path.endswith((".py", ".yaml")) and path.startswith(
                tuple(f"{SRC}{d}/" for d in KIT_MODULE_DIRS) + CATALOG_DIRS
            )
            kits = kits_affected_by(path, graph) if in_kit_modules else None
            if kits is None:
                return [ALL]  # the machinery, shared data, or a module no kit imports
            own, users = kits
            found_own = tests_for_kit(own, test_files) if own else []
            if own and not found_own and not users:
                return [ALL]  # a kit no test names
            chosen.update(found_own)
            for kit in sorted(users - {own}):
                found = tests_for_kit(kit, test_files)
                if not found and not dependants(f"{SRC}contracts/{kit}.py", graph):
                    return [ALL]  # a kit that reaches the file, and no test names it (a helper's users are in the set)
                chosen.update(found)
            continue
        if path.startswith("testkit/"):
            return [ALL]  # packaging
        if PLUGIN_SOURCE.match(path):
            return [ALL]  # the kit tests build real plugins from the libraries
    return sorted(chosen)


def load_tests() -> dict[str, str]:
    return {
        p.relative_to(REPO_ROOT).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((REPO_ROOT / TESTS_DIR).glob("test_*.py"))
    }


def format_outputs(selected: list[str]) -> str:
    return f"run={'true' if selected else 'false'}\ntests={' '.join(selected)}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=None)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "pull_request"))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    args = parser.parse_args(argv)
    everything = args.event != "pull_request"
    paths = [] if everything else ci_paths.changed_files(args.base or ci_paths.default_base(), args.head)
    sys.stdout.write(format_outputs(select(paths, event=args.event, ref=args.ref, test_files=load_tests()) or []))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
