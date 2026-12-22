#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The driver, the session and the contracts import each other in one direction only.

The direction is ``driver -> session -> contracts``: the driver and the session talk to the context through the
``context_host`` contract (``mas.runtime.contracts.context_host``) and never import the implementation, which lives in
``library-standard`` and is built by name from the registry. A loop between them (the one that held
``driver/mocks.py``, ``working_memory_registry.py`` and ``session/state.py`` together) cannot be moved apart one file
at a time, so this test finds the import that closes one.

What counts: every ``import`` and ``from ... import`` of ``mas.runtime`` in a module, at the top of the file or inside a
function (a lazy import is still an import). An import under ``if TYPE_CHECKING:`` is a type, not a dependency: it is
listed by itself, so a new one is a decision. The allowed edges are data (``ALLOWED_EDGES``).
"""

from __future__ import annotations

import ast
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "mas" / "runtime"

AREAS = {
    "contracts": "contracts",
    "driver": "driver",
    "session": "session",
}

# (importer, imported): the only imports between the three areas.
ALLOWED_EDGES = frozenset(
    {
        ("driver", "session"),
        ("driver", "contracts"),
        ("session", "contracts"),
    }
)
# Type-only imports against the direction above: the session names the instance it holds in an annotation, and the
# exchange plugin names the driver's record in one.
TYPING_EDGES = frozenset({("session", "driver"), ("contracts", "driver")})
# The context assembly and the carried-state contract read the time and draw their ids from E-CLOCK, the one place the
# runtime does (so a replay can feed them back): the clock leaf is not a dependency on the driver.
CLOCK_LEAF = frozenset({"driver/executors/clock.py", "driver/executors/__init__.py"})


def _area(rel: str) -> str | None:
    for name, prefix in AREAS.items():
        if rel == f"{prefix}.py" or rel.startswith(f"{prefix}/"):
            return name
    return None


def _module_path(name: str) -> str | None:
    """The file of ``mas.runtime.a.b`` relative to the package, or None when it is not a module of it."""
    if not name.startswith("mas.runtime"):
        return None
    parts = name.split(".")[2:]
    while parts:
        for candidate in ("/".join(parts) + ".py", "/".join(parts) + "/__init__.py"):
            if (PACKAGE / candidate).exists():
                return candidate
        parts.pop()
    return "__init__.py"


def _imports(tree: ast.AST) -> list[tuple[str, bool]]:
    """``(module name, only for typing)`` of every ``mas.runtime`` import in ``tree``."""
    found: list[tuple[str, bool]] = []

    def visit(node: ast.AST, typing: bool) -> None:
        for child in ast.iter_child_nodes(node):
            kind = typing
            if isinstance(child, ast.If) and "TYPE_CHECKING" in ast.dump(child.test):
                for stmt in child.body:
                    visit_one(stmt, True)
                for stmt in child.orelse:
                    visit_one(stmt, typing)
                continue
            visit_one(child, kind)

    def visit_one(node: ast.AST, typing: bool) -> None:
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, typing))
            found.extend((f"{node.module}.{alias.name}", typing) for alias in node.names)
        elif isinstance(node, ast.Import):
            found.extend((alias.name, typing) for alias in node.names)
        visit(node, typing)

    visit(tree, False)
    return found


def _graph() -> tuple[dict[tuple[str, str], set[tuple[str, str]]], dict[tuple[str, str], set[tuple[str, str]]]]:
    """``(edges, typing edges)``; each edge ``(from area, to area)`` holds the module pairs that make it."""
    edges: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    typing_edges: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).as_posix()
        source = _area(rel)
        for name, typing in _imports(ast.parse(path.read_text(encoding="utf-8"))):
            target_rel = _module_path(name)
            if target_rel is None:
                continue
            target = _area(target_rel)
            if source is None or target is None or source == target:
                continue
            if source == "contracts" and target_rel in CLOCK_LEAF:
                continue
            (typing_edges if typing else edges)[(source, target)].add((rel, target_rel))
    return edges, typing_edges


def test_the_three_areas_import_each_other_in_one_direction_only():
    edges, _typing = _graph()
    wrong = {edge: sorted(pairs) for edge, pairs in edges.items() if edge not in ALLOWED_EDGES}
    assert not wrong, "imports against the direction driver -> session -> contracts:\n" + "\n".join(
        f"  {a} -> {b}: {pair[0]} imports {pair[1]}" for (a, b), pairs in sorted(wrong.items()) for pair in pairs
    )


def test_a_type_only_import_against_the_direction_is_listed():
    _edges, typing_edges = _graph()
    against = {edge for edge in typing_edges if edge not in ALLOWED_EDGES}
    assert against == set(TYPING_EDGES), sorted(against ^ set(TYPING_EDGES))


def test_the_allowed_edges_form_no_cycle():
    order = {"driver": 2, "session": 1, "contracts": 0}
    assert all(order[a] > order[b] for a, b in ALLOWED_EDGES), sorted(ALLOWED_EDGES)


def test_the_driver_and_the_session_load_without_the_context_implementation():
    code = (
        "import sys\n"
        "import mas.runtime.driver.instance, mas.runtime.session.state, mas.runtime.contracts.context_host\n"
        "assert 'mas.library.standard.plugins.context.host' not in sys.modules, 'the host was imported'\n"
        "assert 'mas.library.standard.lib.context.working_memory_registry' not in sys.modules, 'registry imported'\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-800:]


# What stays of the context in the runtime: the kernel-side seam (dispatch to the assembler, the provider-payload
# assertion, telemetry) is one contract module. The archive, the working memory, the plugin collection and the host are
# plugins and libraries of library-standard.
def test_the_runtime_keeps_only_the_kernel_side_seam_of_the_context():
    assert (PACKAGE / "contracts" / "context_assembly.py").is_file()
    assert not (PACKAGE / "boundary").exists() and not (PACKAGE / "engine").exists()


def test_the_scan_sees_a_lazy_import_and_ignores_a_type_only_one():
    tree = ast.parse(
        "from mas.runtime.a import b\n"
        "def f():\n    import mas.runtime.c\n"
        "if TYPE_CHECKING:\n    from mas.runtime.d import e\n"
    )
    assert _imports(tree) == [
        ("mas.runtime.a", False),
        ("mas.runtime.a.b", False),
        ("mas.runtime.c", False),
        ("mas.runtime.d", True),
        ("mas.runtime.d.e", True),
    ]
