#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Choose which of the testkit's own tests a change can affect.

Prints ``run=true|false`` and ``tests=<paths>`` lines for GitHub Actions ``GITHUB_OUTPUT``. Everything runs on main,
on a release tag, on a manual run, and on a change to the testkit's core (its machinery, shared data, shared test
helpers, packaging or this workflow). A change to a contract, mock or machine of the kit runs the tests
that name the kit and those of every kit whose contract imports it, directly or not (a shared helper such as ``base``
reaches them all); a change to a catalogue entry runs the tests that name its kit. A change to the source of the
runtime, ``ctl``, a library or a lab component runs the tests that reach that module: those that import it, directly
or through the modules they import, and those of the kit a plugin module belongs to (``library.yaml`` gives its
category, the catalogue the kit), since the tests load plugins by name. A machine spec (``machines/specs/*.yaml``) runs
the tests that reach the code that loads it by name and the machine kit's tests. A file no test reaches, or one that
cannot be read (deleted), runs all of them. Packaging, the testkit's machinery and shared helpers, this script and the
workflow run all of them; any other file runs none. The paths that start this workflow
(``.github/workflows/plugin-certificates.yml``) are the ones this script reacts to; ``tests/test_ci_testkit_tests.py``
checks the two lists agree.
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
CATALOG_DIRS = (f"{SRC}catalog/contracts.d/", f"{SRC}catalog/applies.d/")
# Changes outside the testkit that can move a kit's verdict.
CORE_PREFIXES = (".github/workflows/plugin-certificates.yml", ".github/actions/")
CORE_EXACT = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "Taskfile.yml",
        "scripts/ci_testkit_tests.py",
        "scripts/ci_certify_scope.py",
        "scripts/ci_paths.py",
    }
)
# The source whose changes are placed by the import graph and the plugin manifests, and the packaging of those packages.
PACKAGE_SOURCE = re.compile(r"^(runtime|ctl|library-[^/]+|lab/components/[^/]+)/src/")
PACKAGING = re.compile(r"^(runtime|ctl|testkit|library-[^/]+|lab/components/[^/]+)/pyproject\.toml$")
# Where the repository's own modules live, for the import graph (``testkit/tests`` holds helper modules).
SOURCE_ROOTS = ("runtime/src", "ctl/src", "testkit/src", "testkit/tests", "library-*/src", "lab/components/*/src")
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
    closures: dict[str, set[str]] | None = None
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
                named = tests_naming_module(path, test_files) if in_kit_modules and path.endswith(".py") else []
                if not named:
                    return [ALL]  # the machinery, shared data, or a module no test names
                chosen.update(named)  # a command of the kit that no contract imports: the tests that name it
                continue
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
        if path.startswith("testkit/") or PACKAGING.match(path):
            return [ALL]  # packaging
        if PACKAGE_SOURCE.match(path):
            if closures is None:
                closures = test_closures(test_files)
            placed = tests_reaching(path, closures)
            if placed and "/machines/specs/" in path:
                placed = sorted({*placed, *tests_for_kit("machine", test_files)})  # a loop over every spec reads it too
            if not placed:
                return [ALL]  # a file no kit test reaches and no plugin manifest names: the map cannot place it
            chosen.update(placed)
    return sorted(chosen)


def module_files() -> dict[str, Path]:
    """``{dotted module name: file}`` of the repository's own modules (a package is its ``__init__``)."""
    found: dict[str, Path] = {}
    for pattern in SOURCE_ROOTS:
        for root in sorted(REPO_ROOT.glob(pattern)):
            for file in sorted(root.rglob("*.py")):
                parts = list(file.relative_to(root).with_suffix("").parts)
                if parts[-1] == "__init__":
                    parts.pop()
                if parts:
                    found.setdefault(".".join(parts), file)
    return found


def imported_modules(source: str, module: str, is_package: bool) -> set[str]:
    """The modules a source imports, anywhere in it (a lazy import counts), with the packages on the way to each, which
    Python runs first; a ``from x import y`` names ``x.y`` too, as ``y`` may be a module."""
    base = module if is_package else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            anchor = ".".join(base.split(".")[: len(base.split(".")) - node.level + 1]) if node.level else ""
            head = ".".join(p for p in (anchor, node.module or "") if p)
            names = {head, *(f"{head}.{a.name}" for a in node.names)} if head else {a.name for a in node.names}
        else:
            continue
        for name in names:
            parts = name.split(".")
            found.update(".".join(parts[: i + 1]) for i in range(len(parts)))
    return found


def kit_categories() -> dict[str, set[str]]:
    """``{kit: plugin categories}`` from the catalogue (``contracts.yaml`` and ``contracts.d``), read as text."""
    found: dict[str, set[str]] = {}
    files = [
        REPO_ROOT / SRC / "catalog" / "contracts.yaml",
        *sorted((REPO_ROOT / SRC / "catalog" / "contracts.d").glob("*.yaml")),
    ]
    for file in files:
        if file.is_file():
            for kit, category in re.findall(
                r"^    (\w+):\n\s+category:\s*(\S+)", file.read_text(encoding="utf-8"), re.M
            ):
                found.setdefault(kit, set()).add(category)
    return found


def plugin_modules() -> dict[str, set[str]]:
    """``{category: modules of its plugins}`` from the ``library.yaml`` of every library."""
    found: dict[str, set[str]] = {}
    for file in sorted(REPO_ROOT.glob("library-*/library.yaml")):
        for category, module in re.findall(
            r"^\s*- type:\s*(\S+)\n(?:\s+[a-z_]+:.*\n)*?\s+module:\s*(\S+)", file.read_text(encoding="utf-8"), re.M
        ):
            found.setdefault(category, set()).add(module)
    return found


def test_closures(test_files: dict[str, str]) -> dict[str, set[str]]:
    """``{test file: every module of the repository it reaches}``: what it imports, directly or through the modules
    those import (a lazy import counts), and the plugins of the kit its file name gives (``test_<kit>_kit_catches``),
    which it loads by name through the plugin registry."""
    files = module_files()
    memo: dict[str, set[str]] = {}

    def imports(module: str) -> set[str]:
        if module not in memo:
            file = files[module]
            memo[module] = imported_modules(file.read_text(encoding="utf-8"), module, file.name == "__init__.py")
        return memo[module]

    plugins = plugin_modules()
    kits = kit_categories()
    out: dict[str, set[str]] = {}
    for name, text in test_files.items():
        stem = Path(name).stem
        todo = list(imported_modules(text, f"tests.{stem}", False))
        for kit, categories in kits.items():
            if kit in stem:
                todo.extend(m for c in categories for m in plugins.get(c, ()))
        seen: set[str] = set()
        while todo:
            module = todo.pop()
            if module in seen:
                continue
            seen.add(module)
            if module in files:
                todo.extend(imports(module))
        out[name] = seen
    return out


def tests_naming_module(path: str, test_files: dict[str, str]) -> list[str]:
    """The test files that name the kit module ``path`` (``mas.testkit.a.b`` in an import, a command or a string)."""
    rel = path.removeprefix(SRC).removesuffix(".py").removesuffix("/__init__")
    dotted = "mas.testkit." + rel.replace("/", ".")
    parent, _, stem = dotted.rpartition(".")
    importing = re.compile(rf"from {re.escape(parent)} import [^\n]*\b{re.escape(stem)}\b")
    return sorted(name for name, text in test_files.items() if dotted in text or importing.search(text))


def modules_of(path: str, files: dict[str, Path]) -> set[str]:
    """The modules a changed source file stands for: its own, for a Python file; for a data file, the modules of its
    folder, or when it has none and is a ``.yaml`` spec read by name, the modules that pass its name to a call (the code
    that loads it). Empty when the file is unknown (deleted, or data nothing names)."""
    target = (REPO_ROOT / path).resolve()
    if path.endswith(".py"):
        return {m for m, f in files.items() if f.resolve() == target}
    beside = {m for m, f in files.items() if f.resolve().parent == target.parent}
    if beside or not path.endswith(".yaml") or not target.is_file():
        return beside
    loads = re.compile(rf"""\w\(\s*["']{re.escape(target.stem)}["']""")  # ``load("name")``: the name is an argument
    return {m for m, f in files.items() if loads.search(f.read_text(encoding="utf-8"))}


def tests_reaching(path: str, closures: dict[str, set[str]]) -> list[str]:
    """The tests whose closure holds the module of a changed source file; for a file that is not a module (data), those
    that reach a module of the same folder, or the modules that load it by name (:func:`modules_of`). Empty when the
    file is unknown (deleted, or not Python at all)."""
    modules = modules_of(path, module_files())
    return sorted(name for name, seen in closures.items() if seen & modules)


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
