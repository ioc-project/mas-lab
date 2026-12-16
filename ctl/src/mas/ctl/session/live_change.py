#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One vocabulary for what a plugin declares and what a control call does to a live session.

The vocabulary is the session-tree path of the CLI overrides: ``.agent.spec.models[main].temperature``,
``.session.queue``. A plugin's library row declares, under ``effects``, the paths it ``reads`` and ``writes``. A
control call has an effect, listed in :data:`EFFECTS`. A change to the running spec is a list of the same
``PATH=VALUE`` assignments ``--set`` takes, applied by the same code, and the paths it touched are measured from the
spec before and after, so what was done is compared with what was declared, not with what the caller said.

A pattern covers the paths below it; ``[*]`` stands for any row. Nothing here is specific to one setting.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from mas.runtime.boundary.control.effects import allowed, covers, parse_path
from mas.runtime.spec.path_model import identity_pair

SESSION_ROOT = "session"
_AGENT_DOC = {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "running"}}


def _row_text(name: str, key: str, value: Any) -> str:
    plain = key == "id" and isinstance(value, str) and value.replace("-", "_").replace(".", "_").isidentifier()
    return f"{name}[{value}]" if plain else f"{name}[{key}={value!r}]"


def changed_paths(before: Any, after: Any, prefix: str = ".agent.spec") -> list[str]:
    """The paths below *prefix* whose value differs between *before* and *after*, rows matched by identity."""
    if before == after:
        return []
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        out: list[str] = []
        for key in sorted({*before, *after}, key=str):
            out.extend(changed_paths(before.get(key), after.get(key), f"{prefix}.{key}"))
        return out
    if isinstance(before, list) and isinstance(after, list) and _identified(before) and _identified(after):
        index = {identity_pair(row): row for row in before}
        out = []
        for row in after:
            pair = identity_pair(row)
            name = prefix.rsplit(".", 1)[-1]
            head = prefix.rsplit(".", 1)[0]
            out.extend(changed_paths(index.pop(pair, None), row, f"{head}.{_row_text(name, *pair)}"))
        for pair in index:
            name = prefix.rsplit(".", 1)[-1]
            out.append(f"{prefix.rsplit('.', 1)[0]}.{_row_text(name, *pair)}")
        return out
    return [prefix]


def _identified(rows: list[Any]) -> bool:
    pairs = [identity_pair(row) for row in rows]
    return all(pair is not None for pair in pairs) and len(set(pairs)) == len(pairs)


# ── what a plugin declares ───────────────────────────────────────────────────


def manifest_findings(attributes: Mapping[str, Any], *, plugin: str) -> list[str]:
    """Problems in the ``effects`` of a plugin's library row, found when the plugin is attached."""
    from mas.ctl.overrides.schema import path_is_declared
    from mas.ctl.validate.schemas import load_schema

    effects = attributes.get("effects")
    if effects is None:
        return []
    if not isinstance(effects, Mapping) or set(effects) - {"reads", "writes"}:
        return [f"{plugin}: effects takes only reads and writes"]
    findings: list[str] = []
    for op, patterns in effects.items():
        for text in patterns or ():
            try:
                path = parse_path(str(text))
            except ValueError as exc:
                findings.append(f"{plugin}: effects.{op}: {exc}")
                continue
            if path.root in (SESSION_ROOT, "state"):
                continue
            try:
                known = path_is_declared(load_schema(path.root), path)
            except KeyError:
                known = False
            if not known:
                findings.append(f"{plugin}: effects.{op} names {text!r}, which the {path.root} schema does not declare")
    return findings


# plugin types that act on a live session: a card of these types without effects is flagged when verifying
SESSION_PLUGIN_TYPES = frozenset({"governance", "context_manager", "assembler", "memory", "summarizer"})


def undeclared_finding(row: Mapping[str, Any]) -> str | None:
    """A warning for a library row of a session-acting type that declares no ``effects``; ``None`` otherwise.

    Declaring is optional: the plugin works the same. Only what it does to a live session cannot be verified.
    """
    if row.get("type") not in SESSION_PLUGIN_TYPES or (row.get("attributes") or {}).get("effects") is not None:
        return None
    return f"{row.get('type')}:{row.get('name')} declares no effects; what it changes in a live session is not verified"


def _core_reads() -> tuple[str, ...]:
    """What the LLM engine re-reads when the spec moves: the settings of a model row."""
    from mas.runtime.engine.llm_request import _SAMPLING_KEYS

    keys = {*_SAMPLING_KEYS, "tool_call_recovery", "extra"}
    reasoning = ("effort", "budget_tokens", "exclude", "mode", "think", "include")
    return (
        *(f".agent.spec.models[*].{key}" for key in sorted(keys)),
        *(f".agent.spec.models[*].reasoning.{key}" for key in reasoning),
    )


def registered_readers() -> tuple[str, ...]:
    """The paths some plugin acts on: the engine's own, and the ``effects.reads`` of every registered plugin."""
    from mas.runtime.registry import get_registry

    patterns = list(_core_reads())
    for entry in get_registry().all_entries():
        patterns.extend(str(p) for p in ((entry.attributes or {}).get("effects") or {}).get("reads") or ())
    return tuple(patterns)


# ── a change to the running spec ─────────────────────────────────────────────


def assignments_for(changes: Mapping[str, Any]) -> list[str]:
    """``{path: value}`` as the ``PATH=VALUE`` strings the CLI overrides take (JSON is YAML)."""
    return [f"{path}={json.dumps(value)}" for path, value in changes.items()]


def apply_overrides(spec: dict[str, Any], delta: Any) -> None:
    """The spec log's applier for an ``overrides`` delta: the CLI's override code, on the running spec."""
    from mas.ctl.overrides.apply import apply_manifest_overrides

    document = {**_AGENT_DOC, "spec": spec}
    result = apply_manifest_overrides(document, delta.payload["assignments"], validate=False, schema_kind="agent")
    spec.clear()
    spec.update(result["spec"])


def introduced_findings(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """What is wrong with *after* at a path that was fine in *before*: schema errors and catalog refusals."""
    from mas.ctl.validate import validate_data
    from mas.ctl.validate.model_settings import model_setting_findings

    def issues(spec: Mapping[str, Any]) -> dict[str, str]:
        result = validate_data({**_AGENT_DOC, "spec": dict(spec)}, kind="agent", resolve_refs=False)
        found = {f"spec.{i.path}" if i.path else "spec": i.message for i in result.issues if i.level == "error"}
        for finding in model_setting_findings(spec):
            where, _, message = finding.partition(": ")
            found[f"spec.{where}"] = message
        return found

    was, now = issues(before), issues(after)
    return [f"{where}: {message}" for where, message in sorted(now.items()) if where not in was]


def change_findings(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    reads: frozenset[str] | None,
    writes: frozenset[str] | None,
    readers: Iterable[str],
) -> list[str]:
    """Everything a live change must satisfy, judged on what it did to the spec, not on what it said it would do."""
    findings: list[str] = []
    readers = tuple(readers)
    for path in changed_paths(before, after):
        if not allowed(reads, writes, "write", path):
            findings.append(f"{path}: the caller did not declare it in effects.writes")
        if not covers(readers, path):
            findings.append(f"{path}: no plugin declares it reads this path, so a change would have no effect")
    return findings + introduced_findings(before, after)
