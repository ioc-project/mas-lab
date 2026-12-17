#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Architecture guard: generic code names no tool, a plugin does not import another plugin, no package reaches into
another package's private names.

1. Generic code (the runtime, ctl, the lab, and ``library-standard/lib``) imports nothing from ``library_ioa`` and has
   no string, name or attribute that is a tool (:data:`TOOLS`). A tool lives in a plugin named after it; generic code
   reaches it through a declared contract and the registry.
2. A module under ``plugins/<a>/`` does not import ``plugins/<b>/`` (of any library). What two plugins share is a
   contract in ``lib/``, not a module of one of them.
3. ``from <other package> import _name`` does not happen: a name another package needs is made public.

``EDGES``, ``GENERIC_IMPORTS`` and ``PRIVATE`` list every case left, with the reason. Like the other guards in this
folder the lists are exact: the test fails on a case that is not listed and on a listed case that is gone, so the
lists can only shrink.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STD = "library-standard/src/mas/library/standard"
IOA = "library-ioa/src/library_ioa"

TOOLS = re.compile(r"agentbridge|polis|shadi|did[-_:]key|\bslim\b|slim_|agntcy", re.IGNORECASE)

PACKAGES = {  # source tree -> top package, for rule 3
    "runtime/src": "mas.runtime",
    "ctl/src": "mas.ctl",
    "lab/components": "mas.lab",
    "library-standard/src": "mas.library.standard",
    "library-ioa/src": "library_ioa",
    "library-lab/src": "mas.library.lab",
    "library-kg/src": "mas.library.kg",
    "library-eval/src": "mas.library.eval",
    "library-skills/src": "mas.library.skills",
    "library-telemetry/src": "mas.library.telemetry",
}

GENERIC = [
    "runtime/src",
    "ctl/src",
    f"{STD}/lib",
    *[f"lab/components/{c}/src" for c in ("bench", "controller", "core")],
]

GENERIC_IMPORTS: dict[tuple[str, str], str] = {}

# rule 2: (importing plugin, imported plugin): reason
EDGES = {
    (f"{IOA}/plugins/a2a", f"{IOA}/plugins/http_layer"): "the shared bounded HTTP send helper lives in http_layer",
    (f"{IOA}/plugins/a2a", f"{IOA}/plugins/slim"): "the slimrpc binding of A2A rides the SLIM link",
    (f"{IOA}/plugins/mcp", f"{IOA}/plugins/http_layer"): "the shared bounded HTTP send helper lives in http_layer",
    (
        f"{IOA}/plugins/slim",
        f"{IOA}/plugins/identity",
    ): "SlimIdentity, a protocol a scheme implements, lives in identity",
    (
        f"{IOA}/plugins/slim",
        f"{STD}/plugins/identity",
    ): "lookup_scheme: the scheme registry lives in the identity layer",
    (f"{STD}/plugins/delegation", f"{STD}/plugins/system_tools"): "the delegator reads the send tool's schema",
    (f"{STD}/plugins/layers", f"{STD}/plugins/llm"): "the structured layer reuses the LLM provider call",
    (f"{STD}/plugins/system_tools", f"{STD}/plugins/hitl"): "the wrappers ask the HITL responder",
    (f"{STD}/plugins/system_tools", f"{STD}/plugins/send_api"): "the send tool uses the send API plugin",
    (f"{STD}/plugins/tools", f"{STD}/plugins/system_tools"): "the local tool provider lists the system tools",
}

# rule 3 has no exceptions: a name another package needs is public.
PRIVATE: dict[tuple[str, str, str], str] = {}


def _files(*roots: str) -> list[Path]:
    return sorted(p for r in roots for p in (ROOT / r).rglob("*.py") if "/tests" not in p.as_posix())


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _docstrings(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _imports(tree: ast.AST) -> list[tuple[int, str, list[str]]]:
    out: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.append((node.lineno, node.module, [a.name for a in node.names]))
        elif isinstance(node, ast.Import):
            out.extend((node.lineno, a.name, []) for a in node.names)
    return out


def _exact(found: set, allowed: dict, what: str) -> None:
    assert not found - set(allowed), (
        f"{what} not in the list (fix it, or list it with the reason): {sorted(found - set(allowed))}"
    )
    assert not set(allowed) - found, f"{what} listed but gone (delete the row): {sorted(set(allowed) - found)}"


def test_generic_code_imports_no_library_ioa_and_names_no_tool() -> None:
    imports: set[tuple[str, str]] = set()
    named: list[str] = []
    for path in _files(*GENERIC):
        tree = _tree(path)
        skip = _docstrings(tree)
        for _line, module, _ in _imports(tree):
            if module == "library_ioa" or module.startswith("library_ioa."):
                imports.add((_rel(path), module))
        for node in ast.walk(tree):
            text = None
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                text = node.value if len(node.value) < 80 else None
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                text = node.name
            elif isinstance(node, ast.Name):
                text = node.id
            elif isinstance(node, ast.Attribute):
                text = node.attr
            if text and TOOLS.search(text) and text != "library_ioa":
                named.append(f"{_rel(path)}:{node.lineno}: {text!r}")
    assert not named, f"generic code names a tool; put it in a plugin and declare it on the plugin row: {named}"
    _exact(imports, GENERIC_IMPORTS, "generic code imports library_ioa:")


def _plugin_of(path: Path, module: str | None = None) -> str | None:
    """The ``.../plugins/<name>`` directory of a file path, or of a dotted module name."""
    if module is None:
        parts = _rel(path).split("/")
    else:
        top, _, rest = module.partition(".")
        if module.startswith("mas.library.standard."):
            parts = [*STD.split("/"), *module.removeprefix("mas.library.standard.").split(".")]
        elif top == "library_ioa":
            parts = [*IOA.split("/"), *rest.split(".")]
        else:
            return None
    if "plugins" not in parts:
        return None
    at = parts.index("plugins")
    return "/".join(parts[: at + 2]) if len(parts) > at + 2 else None


def test_a_plugin_does_not_import_another_plugin() -> None:
    found: set[tuple[str, str]] = set()
    for path in _files(f"{STD}/plugins", f"{IOA}/plugins"):
        mine = _plugin_of(path)
        for _, module, _ in _imports(_tree(path)):
            theirs = _plugin_of(path, module)
            if mine and theirs and mine != theirs:
                found.add((mine, theirs))
    _exact(found, EDGES, "plugin imports another plugin:")


def test_no_package_imports_a_private_name_of_another() -> None:
    found: set[tuple[str, str, str]] = set()
    for tree_root, owner in PACKAGES.items():
        for path in _files(tree_root):
            for _, module, names in _imports(_tree(path)):
                other = next((o for o in PACKAGES.values() if module == o or module.startswith(o + ".")), None)
                if other is None and module.startswith("mas.") and owner == "mas.runtime":
                    continue
                if other is None and module.startswith("mas."):
                    other = "mas.runtime"  # the top-level modules of the runtime package (library_catalog, ...)
                if other and other != owner:
                    found.update((_rel(path), module, n) for n in names if n.startswith("_") and not n.startswith("__"))
    _exact(found, PRIVATE, "private name imported across packages:")


def test_every_declared_layer_relation_names_a_provided_capability_and_a_strict_one_says_why() -> None:
    """A need nobody provides is a typo; a strict need of our own layers must say why it cannot do without it."""
    import yaml

    provided: set[str] = set()
    wanted: dict[str, list[str]] = {}
    strict_without_why: list[str] = []
    for library in sorted(ROOT.glob("library-*/library.yaml")):
        for row in yaml.safe_load(library.read_text(encoding="utf-8")).get("plugins", []):
            if row.get("type") != "layer":
                continue
            attrs = row.get("attributes") or {}
            provided.update(attrs.get("provides") or [])
            for name in (*(attrs.get("requires_below") or []), *(attrs.get("recommends_below") or [])):
                wanted.setdefault(name, []).append(row["name"])
            if attrs.get("requires_below") and not str(attrs.get("why") or "").strip():
                strict_without_why.append(row["name"])
    missing = {k: v for k, v in wanted.items() if k not in provided}
    assert not missing, f"capabilities no layer provides: {missing}"
    assert not strict_without_why, f"strict needs without a written `why`: {strict_without_why}"
