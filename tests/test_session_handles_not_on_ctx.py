#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a session lends to its plugins is read from the session handles, never off the context host.

``SessionHandles`` (``mas.runtime.contracts.session_handles``) holds the ids of the run, the skill objects, the
sub-agent switches and the control handles. The context host keeps the conversation and has none of them, so a read
``ctx.skill_registry`` (or ``getattr(ctx, "skill_registry", None)``) finds nothing and a write sets a name nobody
reads. This test finds every such read or write in the source of the repository and in its tests, with ``ast``:

* an attribute read or written whose name is one of ``REMOVED`` and whose object is not the handles (a name or an
  attribute called ``handles``), unless it is the callee of a call (``spec_log.current_spec(...)``, a method that
  shares the name);
* ``getattr`` / ``hasattr`` / ``setattr`` / ``delattr`` with one of the names as a string, on anything but the handles;
* a double of a context built with one of the names (``SimpleNamespace(skill_registry=...)``, or a class body
  that sets one).

``session_id`` and ``agent_id`` are not in the list: a sealed tool context and a tool call context carry their own.
The host class itself must not declare any of the names.
"""

from __future__ import annotations

import ast
import dataclasses
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REMOVED = frozenset(
    {
        "skill_registry",
        "skill_session_state",
        "activated_skills_plugin",
        "skill_pin_activated",
        "skill_allow_unload",
        "subagent_templates",
        "allow_subagent_spawning",
        "allow_control_tools",
        "layer_control",
        "plugin_control",
        "current_spec",
        "on_stream_chunk",
        "state_registry",
    }
)
# What a double of a context is built with: a keyword naming a removed field builds a context that has it.
HOSTS = frozenset({"SimpleNamespace", "AutoCtxAssembler", "new_context_host"})
HANDLES_ANYWHERE = {"runtime/src/mas/runtime/contracts/session_handles.py", "tests/test_session_handles_not_on_ctx.py"}
SKIP_DIRS = {"archive", ".git", "node_modules", ".venv", "build", "dist", "__pycache__"}
ROOTS = (
    "runtime",
    "ctl",
    "testkit",
    "tests",
    "lab",
    "demo-ui",
    "library-eval",
    "library-ioa",
    "library-kg",
    "library-lab",
    "library-samples",
    "library-skills",
    "library-standard",
    "library-telemetry",
)


def _parse(src: str) -> ast.AST:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(src)


def _python_files():
    for top in ROOTS:
        base = ROOT / top
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if not SKIP_DIRS.intersection(path.relative_to(ROOT).parts):
                yield path


def _is_handles(node: ast.AST) -> bool:
    """``handles``, ``self.handles``, ``ctx.handles`` or the call of a function named ``..handles``."""
    if isinstance(node, ast.Call):
        node = node.func
    return (isinstance(node, ast.Name) and node.id.endswith("handles")) or (
        isinstance(node, ast.Attribute) and node.attr.endswith("handles")
    )


def reads_of_removed_names(tree: ast.AST) -> list[tuple[int, str]]:
    callees = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in REMOVED:
            if id(node) in callees or _is_handles(node.value):
                continue
            found.append((node.lineno, f".{node.attr}"))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "hasattr", "setattr", "delattr"}
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in REMOVED
            and not _is_handles(node.args[0])
        ):
            found.append((node.lineno, f'{node.func.id}(..., "{node.args[1].value}")'))
        elif isinstance(node, ast.Call) and _callee(node) in HOSTS:
            found += [(node.lineno, f"{_callee(node)}({kw.arg}=...)") for kw in node.keywords if kw.arg in REMOVED]
        elif isinstance(node, ast.ClassDef):
            for stmt in node.body:
                targets = (
                    stmt.targets
                    if isinstance(stmt, ast.Assign)
                    else [stmt.target]
                    if isinstance(stmt, ast.AnnAssign)
                    else []
                )
                found += [
                    (stmt.lineno, f"class {node.name}: {t.id} = ...")
                    for t in targets
                    if isinstance(t, ast.Name) and t.id in REMOVED
                ]
    return found


def _callee(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def test_nothing_reads_what_the_session_owns_off_the_context():
    offenders = []
    for path in _python_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in HANDLES_ANYWHERE:
            continue
        try:
            tree = _parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        offenders += [f"{rel}:{line}: {what}" for line, what in reads_of_removed_names(tree)]
    assert not offenders, "read off the context what the session handles own:\n" + "\n".join(sorted(offenders))


def test_the_host_declares_none_of_them():
    from mas.library.standard.plugins.context.host import AutoCtxAssembler
    from mas.runtime.contracts.session_handles import SessionHandles

    host_fields = {f.name for f in dataclasses.fields(AutoCtxAssembler)}
    assert not host_fields & REMOVED, sorted(host_fields & REMOVED)
    assert not host_fields & {"session_id", "agent_id", "correlation_id"}
    assert REMOVED <= {f.name for f in dataclasses.fields(SessionHandles)}


def test_the_scan_sees_a_read_and_a_probe():
    tree = _parse(
        'x = ctx.skill_registry\ny = getattr(ctx, "plugin_control", None)\nz = handles.skill_registry\n'
        "w = session_handles(ctx).skill_registry\nv = SimpleNamespace(on_stream_chunk=f)\n"
        "class C:\n    state_registry = 1\n"
    )
    assert sorted(what for _line, what in reads_of_removed_names(tree)) == sorted(
        [
            ".skill_registry",
            'getattr(..., "plugin_control")',
            "SimpleNamespace(on_stream_chunk=...)",
            "class C: state_registry = ...",
        ]
    )
