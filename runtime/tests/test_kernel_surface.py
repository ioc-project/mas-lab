#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The port surface of the kernel: the Python it runs that is neither table data, nor a named pure function, nor an
executor binding. A port to another language has to rewrite that part by hand; the rest is read off the tables.

Table data is ``kernel.yaml``, ``peers.yaml`` and ``stores.yaml``. A named pure function is one the tables name
(``functions``, ``computed``, ``bindings.pure``, the operations of ``stores.yaml``). An executor binding is one
``bindings.executors`` names, or any code of ``mas.runtime.edge`` (the envelope, the bus, the checkpoint codec).
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import mas.runtime.kernel as kernel_pkg
from mas.runtime.kernel import control
from mas.runtime.spec.yaml_errors import safe_yaml_load

KERNEL = Path(kernel_pkg.__file__).parent
EDGE = KERNEL.parent / "edge"
#: The files of the kernel that are not carriers: what a port writes once, for any table. The interpreters read the
#: tables (``kernel.yaml``, ``peers.yaml``, ``stores.yaml``) and run them; the values are the typed state they move.
INTERPRETERS = {
    "control.py": "the engine of kernel.yaml: facts, rows, the first row that holds, the carrier that runs its steps",
    "actions.py": "the compiler of the actions a step or a word is written in",
    "peers.py": "the engine of peers.yaml: one function that steps the ten peer states",
    "store.py": "the engine of stores.yaml: a store is a value and operations named by the table",
}
VALUES = {
    "state.py": "the product state and the run ledger as values, as the machines and the contracts read them",
    "types.py": "the enums and the hold of the state",
    "config.py": "the kernel's configuration (a record the spec fills)",
    "calls.py": "the value of the calls store (its operations are named by stores.yaml)",
    "holds.py": "the value of the holds store",
    "facts.py": "the value of the facts store",
    "ledger.py": "the value of the run ledger and its row",
    "coupling.py": "the governance decision words",
    "coord_hook.py": "the hooks of the coordination the table names",
    "__init__.py": "the exports",
}
#: What the surface may not grow past (lines of code; lower it when the kernel gets thinner): all of it, and the
#: carriers (the files that are neither an interpreter nor a value). What is left in a carrier is the glue to the world
#: outside the tables: the atomic step with its rollback, the pattern adapter, the envelope reads, the run's record.
CEILING = 1886
CARRIER_CEILING = 737


def _yaml(name: str) -> dict:
    return safe_yaml_load((KERNEL / name).read_text(encoding="utf-8"))


def code_lines(tree: ast.Module, source: str) -> set[int]:
    """The lines that hold code: not blank, not a comment, not a docstring."""
    doc: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                doc.update(range(first.lineno, first.end_lineno + 1))
    return {
        n for n, line in enumerate(source.splitlines(), start=1) if line.strip() and not line.strip().startswith("#")
    } - doc


def _named() -> dict[str, set[str]]:
    """The functions the tables name, by module file stem: ``Class.method`` or ``function``."""
    table, stores = _yaml("kernel.yaml"), _yaml("stores.yaml")
    paths = [*table["bindings"]["executors"], *table["bindings"]["pure"], *table["functions"].values()]
    paths += [body["by"] for body in table["computed"].values()]
    named: dict[str, set[str]] = {}
    for path in paths:
        module, _, name = path.partition(":")
        named.setdefault(module.rsplit(".", 1)[-1], set()).add(name)
    for store, body in stores.items():
        if isinstance(body, dict) and "ops" in body:
            named.setdefault(store, set()).update(row["fn"] for row in body["ops"].values())
    return named


def surface() -> dict[str, tuple[int, int]]:
    """For each file of the kernel: (lines of code, lines of those that are the port surface)."""
    named, out = _named(), {}
    for path in sorted(KERNEL.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        code = code_lines(tree, source)
        classified: set[int] = set()
        for top in tree.body:
            inside = [top] if isinstance(top, ast.FunctionDef) else top.body if isinstance(top, ast.ClassDef) else []
            for node in inside:
                if not isinstance(node, ast.FunctionDef):
                    continue
                name = node.name if node is top else f"{top.name}.{node.name}"
                if name in named.get(path.stem, ()):
                    classified.update(
                        range(min([node.lineno, *(d.lineno for d in node.decorator_list)]), node.end_lineno + 1)
                    )
        out[path.name] = (len(code), len(code - classified))
    return out


def test_every_carrier_method_is_named_by_the_tables() -> None:
    control.events()
    table = _yaml("kernel.yaml")["bindings"]
    bound = {p.partition(":")[2] for p in [*table["executors"], *table["pure"]]}
    methods = {
        f"{klass.__name__}.{name}"
        for klass in set(control.CARRIED.values())
        for name, fn in vars(klass).items()
        if name.startswith(("do_", "say_")) and callable(fn)
    }
    assert methods <= bound, sorted(methods - bound)
    for path in [*table["executors"], *table["pure"]]:  # and what the table names is there
        module, _, name = path.partition(":")
        target = importlib.import_module(module)
        for part in name.split("."):
            target = getattr(target, part)


def test_the_port_surface_of_the_kernel_stays_under_its_ceiling() -> None:
    rows = surface()
    total, left = sum(c for c, _ in rows.values()), sum(s for _, s in rows.values())
    assert 0 < left <= CEILING, (total, left, {n: s for n, (_, s) in rows.items() if s})
    carriers = {n: s for n, (_, s) in rows.items() if n not in INTERPRETERS and n not in VALUES}
    assert sum(carriers.values()) <= CARRIER_CEILING, carriers


def test_every_file_of_the_kernel_is_a_carrier_an_interpreter_or_a_value() -> None:
    """A new file of the kernel is a carrier unless it is named above with the reason it is not."""
    files = {path.name for path in KERNEL.glob("*.py")}
    assert set(INTERPRETERS) | set(VALUES) <= files, sorted((set(INTERPRETERS) | set(VALUES)) - files)
