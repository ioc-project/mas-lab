#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract catalogue: what each kind of plugin must guarantee, and which invariants check it.

``catalog/contracts.yaml`` is the one place that says, per kind of plugin, what the kernel relies on (its properties),
which invariants of the kit check each, and what nothing checks yet. ``mas-ctl verify`` confronts it with the
certificates; :func:`problems` keeps it equal to the code (every invariant is in a property, every property's invariants
exist, every registry category is a kind or says why it is not).
"""

from __future__ import annotations

import functools
import hashlib
import importlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).with_name("catalog") / "contracts.yaml"
GAP_KINDS = {
    "open": "could be checked and is not yet",
    "elsewhere": "owned by the kernel or the host, checked there",
    "needs_live": "needs a network, a live service or a real wait",
    "plugin_specific": "the meaning depends on the plugin, so no generic check",
    "bounded": "a bound of the check itself (depth, counters)",
    "not_applicable": "no plugin can exercise it today",
}

FRAGMENTS = PATH.with_name("contracts.d")
APPLIES = PATH.with_name("applies.d")
MACHINES = {"mealy", "state", "function", "wrap"}
CLASSES = {"structure", "safety", "liveness", "determinism", "mealy", "isolation", "security", "resilience"}
TIERS = ("sanity", "contract", "invariant", "composition")
SEVERITIES = ("high", "medium", "low")


@functools.cache
def load() -> dict[str, Any]:
    """The catalogue: ``contracts.yaml`` plus one fragment per kind in ``contracts.d/`` (``spec: {kinds: {...}}``).

    A category that a kind covers is dropped from the ``uncovered`` ledger."""
    spec = yaml.safe_load(PATH.read_text(encoding="utf-8"))["spec"]
    for fragment in sorted(FRAGMENTS.glob("*.yaml")):
        extra = yaml.safe_load(fragment.read_text(encoding="utf-8"))["spec"]
        for name, entry in (extra.get("kinds") or {}).items():
            if name in spec["kinds"]:
                raise ValueError(f"{fragment.name}: kind {name} is already in the catalogue")
            spec["kinds"][name] = entry
            (spec.get("uncovered") or {}).pop(entry["category"], None)
        spec["spec_properties"] = [*spec.get("spec_properties", []), *(extra.get("spec_properties") or [])]
    return spec


def _files() -> list[Path]:
    return [PATH, *sorted(FRAGMENTS.glob("*.yaml")), *sorted(APPLIES.glob("*.yaml"))]


@functools.cache
def applicability(checks: str) -> tuple[dict[str, str], dict[str, str]]:
    """``(features, requires)`` of a kit (``applies.d/<checks>.yaml``): the optional features a plugin of the kind can
    declare, each with what declaring it means, and the invariants that hold only for a plugin that declares one.

    An invariant not in ``requires`` is part of the contract of every plugin of the kind."""
    path = APPLIES / f"{checks}.yaml"
    if not path.exists():
        return {}, {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return dict(data.get("features") or {}), dict(data.get("requires") or {})


def digest() -> str:
    h = hashlib.sha256()
    for f in _files():
        h.update(f.read_bytes())
    return h.hexdigest()


def kinds() -> dict[str, dict]:
    return load()["kinds"]


def properties(kind: str) -> list[dict]:
    return kinds()[kind]["properties"]


def invariants_of(kind: str) -> dict[str, str]:
    """``{id: statement}`` of the kit's invariants for a kind (empty when it has no checks)."""
    entry = kinds()[kind]
    if not entry.get("checks"):
        return {}
    module = importlib.import_module(f"mas.testkit.contracts.{entry['checks']}")
    return {i: statement for i, (statement, _) in module.INVARIANTS.items()}


def slots() -> list[tuple[str, str, str]]:
    """``(spec path, kind, shape)`` for every place an agent spec names a plugin of a kind with a contract."""
    return [(s["path"], kind, s["shape"]) for kind, e in kinds().items() for s in e.get("slots") or []]


def uncovered_slots() -> list[tuple[str, str, str]]:
    """``(spec path, category, shape)`` for the places a spec names a plugin of a category with no contract yet."""
    return [(s["path"], c, s["shape"]) for c, e in uncovered().items() for s in e.get("slots") or []]


def uncovered() -> dict[str, dict]:
    """Registry categories with no contract yet: ``{category: {reason, slots}}``."""
    return load().get("uncovered") or {}


def _labels(where: str, prop: dict) -> list[str]:
    out = []
    if prop.get("tier") not in TIERS:
        out.append(f"{where}: tier {prop.get('tier')!r} is not one of {list(TIERS)}")
    if prop.get("severity") not in SEVERITIES:
        out.append(f"{where}: severity {prop.get('severity')!r} is not one of {list(SEVERITIES)}")
    return out


def _applicability_problems(where: str, checks: str | None, known: dict[str, str]) -> list[str]:
    """The applicability table of a kit against its invariants: each invariant it names exists, each feature it names is
    described, and each feature described is needed by some invariant."""
    if not checks:
        return []
    features, requires = applicability(checks)
    out = [
        f"{where}: applies.d/{checks}.yaml requires {i}, which is not an invariant of the kit"
        for i in requires
        if i not in known
    ]
    out += [
        f"{where}: {i} requires {f!r}, which the table does not describe"
        for i, f in requires.items()
        if f not in features
    ]
    out += [
        f"{where}: feature {f!r} is described and no invariant requires it"
        for f in features
        if f not in requires.values()
    ]
    return out


def problems(registry_categories: set[str] | None = None) -> list[str]:
    """What is wrong with the catalogue against the code; empty when they agree."""
    out: list[str] = []
    spec = load()
    for kind, entry in spec["kinds"].items():
        where = f"kind {kind}"
        for key in ("category", "resource", "contract", "machine", "properties"):
            if not entry.get(key):
                out.append(f"{where}: no {key}")
        if entry.get("machine") not in MACHINES:
            out.append(f"{where}: machine {entry.get('machine')!r} is not one of {sorted(MACHINES)}")
        module, _, name = str(entry.get("contract", "")).partition(":")
        try:
            if not hasattr(importlib.import_module(module), name):
                out.append(f"{where}: {module} has no {name}")
        except ImportError as exc:
            out.append(f"{where}: cannot import {module}: {exc}")
        known = invariants_of(kind)
        out += _applicability_problems(where, entry.get("checks"), known)
        used: set[str] = set()
        seen: set[str] = set()
        for prop in entry["properties"]:
            pid = prop.get("id", "?")
            if pid in seen:
                out.append(f"{where}: property {pid} is listed twice")
            seen.add(pid)
            if prop.get("class") not in CLASSES:
                out.append(f"{where}.{pid}: class {prop.get('class')!r} is not one of {sorted(CLASSES)}")
            out += _labels(f"{where}.{pid}", prop)
            if not isinstance(prop.get("composes"), bool):
                out.append(f"{where}.{pid}: composes must be true or false")
            if not prop.get("statement") and not prop.get("gap"):
                out.append(f"{where}.{pid}: no statement")
            ids = prop.get("invariants") or []
            if not ids and not prop.get("gap"):
                out.append(f"{where}.{pid}: no invariant and no gap reason")
            if prop.get("gap") and prop.get("gap_kind") not in GAP_KINDS:
                out.append(f"{where}.{pid}: gap_kind must be one of {', '.join(GAP_KINDS)}")
            if ids and prop.get("gap"):
                out.append(f"{where}.{pid}: has invariants and a gap reason")
            for inv in ids:
                if inv not in known:
                    out.append(f"{where}.{pid}: invariant {inv} does not exist")
                used.add(inv)
        out += [f"{where}: invariant {i} is in no property" for i in known if i not in used]
    for prop in spec.get("spec_properties") or []:
        out += _labels(f"spec property {prop.get('id', '?')}", prop)
    for category, entry in uncovered().items():
        if not isinstance(entry, dict) or not entry.get("reason"):
            out.append(f"uncovered {category}: no reason")
    if registry_categories is not None:
        covered = {e["category"] for e in spec["kinds"].values()} | set(uncovered())
        out += [
            f"registry category {c} is neither a kind nor listed as uncovered"
            for c in sorted(registry_categories - covered)
        ]
        out += [
            f"{c} is listed as uncovered and as a kind"
            for c in sorted(set(uncovered()) & {e["category"] for e in spec["kinds"].values()})
        ]
    return out


def evaluate(kind: str, verdicts: dict[str, tuple[str, str]], outside: Iterable[str] = ()) -> list[dict]:
    """Each property of a kind against the verdicts of a certificate (``{invariant id: (verdict, detail)}``).

    ``outside`` lists the invariants the plugin's certificate leaves out because they are not in its contract.
    ``guaranteed`` all its invariants hold; ``violated`` one fails; ``not_checked`` one was skipped or has no verdict;
    ``not_applicable`` every invariant of it is outside the plugin's contract (no such feature);
    ``gap`` no invariant checks it, with the reason."""
    out = []
    for prop in properties(kind):
        row = {
            "id": prop["id"],
            "statement": prop.get("statement", ""),
            "class": prop["class"],
            "tier": prop["tier"],
            "severity": prop["severity"],
            "composes": prop["composes"],
        }
        ids = prop.get("invariants") or []
        if not ids:
            out.append({**row, "state": "gap", "why": prop["gap"], "gap_kind": prop.get("gap_kind", "open")})
            continue
        ids = [i for i in ids if i not in outside]  # left out of the certificate: not in this plugin's contract
        if not ids:
            out.append({**row, "state": "not_applicable", "invariants": [], "why": "not in this plugin's contract"})
            continue
        got = {i: verdicts.get(i, ("missing", "the certificate has no verdict for it")) for i in ids}
        bad = [i for i, (v, _) in got.items() if v in ("fail", "error")]
        skipped = [i for i, (v, _) in got.items() if v in ("skip", "missing")]
        if bad:
            out.append(
                {**row, "state": "violated", "invariants": ids, "why": "; ".join(f"{i}: {got[i][1]}" for i in bad)}
            )
        elif skipped:
            out.append(
                {
                    **row,
                    "state": "not_checked",
                    "invariants": ids,
                    "why": "; ".join(f"{i}: {got[i][1]}" for i in skipped),
                }
            )
        else:
            out.append({**row, "state": "guaranteed", "invariants": ids})
    return out
