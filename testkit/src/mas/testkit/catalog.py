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
MAP = PATH.with_name("mas_properties.yaml")
LEVELS = ("machine", "mas")
EVIDENCE = ("tested", "reviewed", "assumed")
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
    return [PATH, MAP, *sorted(FRAGMENTS.glob("*.yaml")), *sorted(APPLIES.glob("*.yaml"))]


@functools.cache
def mas_map() -> dict[str, Any]:
    """``{assumptions, properties}`` of ``mas_properties.yaml``: the properties of a whole machine or MAS, the
    invariants each needs of each kind on its path, and what each invariant takes on trust from the kernel."""
    spec = yaml.safe_load(MAP.read_text(encoding="utf-8"))["spec"]
    return {
        "assumptions": spec.get("assumptions") or {},
        "properties": spec.get("properties") or {},
        "local": spec.get("local") or {},
    }


def mas_properties() -> dict[str, dict]:
    return mas_map()["properties"]


def supports(kind: str, inv_id: str) -> list[dict[str, str]]:
    """The properties of a machine or a MAS that invariant ``inv_id`` of ``kind`` supports, each with the assumption it
    makes of the kernel. Empty: the invariant checks only the contract of its own kind."""
    return [
        {"property": pid, "assumes": need["assumes"]}
        for pid, prop in mas_properties().items()
        for need in prop.get("needs") or []
        if need["kind"] == kind and inv_id in need["invariants"]
    ]


def core_machines() -> dict[str, str]:
    """``{machine: why}`` of the machines the runtime cannot run without (``core: true`` in ``machine.yaml``)."""
    rows = (load()["kinds"].get("machine_conformance") or {}).get("machines") or {}
    return {name: str(row.get("why", "")) for name, row in rows.items() if row.get("core") is True}


def _machine_problems() -> list[str]:
    entry = load()["kinds"].get("machine_conformance")
    if entry is None:
        return []
    rows = entry.get("machines") or {}
    out = [
        f"machine {n}: not one of the machines the kit covers" for n in rows if n not in (entry.get("plugins") or [])
    ]
    out += [f"machine {n}: core must be true or false" for n, r in rows.items() if not isinstance(r.get("core"), bool)]
    out += [f"machine {n}: no reason for core" for n, r in rows.items() if not r.get("why")]
    out += [f"machine {n}: no core flag" for n in entry.get("plugins") or [] if n not in rows]
    return out


def _named() -> set[tuple[str, str]]:
    return {(n["kind"], i) for p in mas_properties().values() for n in p.get("needs") or [] for i in n["invariants"]}


def local_reason(kind: str, inv_id: str) -> str | None:
    """Why invariant ``inv_id`` of ``kind`` is marked ``local`` (it checks the contract of its own kind and no property
    of a machine or of the MAS rests on it), or ``None`` when it is not marked: it is named by a property, or it is
    unmarked, which :func:`map_problems` reports."""
    if (kind, inv_id) in _named():
        return None
    local = mas_map()["local"]
    explicit = (local.get("invariants") or {}).get(kind) or {}
    if inv_id in explicit:
        return str(explicit[inv_id])
    default = (local.get("kinds") or {}).get(kind)
    return str(default["reason"]) if default and default.get("reason") else None


def supported() -> tuple[int, int, int]:
    """``(invariants that support a property, invariants marked local, invariants of every kit)``."""
    every = {(k, i) for k in kinds() for i in invariants_of(k)}
    named = len(every & _named())
    local = sum(1 for k, i in every if local_reason(k, i) is not None)
    return named, local, len(every)


def _local_problems() -> list[str]:
    """Every invariant names a property or is marked ``local``, with a reason: by the default of its kind (which counts
    the invariants it covers, so a new one in the kind is not marked by being added) or by an explicit entry."""
    out: list[str] = []
    local = mas_map()["local"]
    defaults, explicit = local.get("kinds") or {}, local.get("invariants") or {}
    named = _named()
    for kind in [*defaults, *explicit]:
        if kind not in kinds():
            out.append(f"local {kind}: no such kind")
    for kind in kinds():
        known = invariants_of(kind)
        mine = explicit.get(kind) or {}
        for inv_id, reason in mine.items():
            if inv_id not in known:
                out.append(f"local {kind}: no invariant {inv_id}")
            elif (kind, inv_id) in named:
                out.append(f"local {kind} {inv_id}: a property names it, so it is not local")
            elif not reason:
                out.append(f"local {kind} {inv_id}: no reason")
        rest = [i for i in known if (kind, i) not in named and i not in mine]
        default = defaults.get(kind)
        if default is None:
            if rest:
                out.append(f"{kind}: {', '.join(rest)} name no property and are not marked local")
            continue
        if not default.get("reason"):
            out.append(f"local {kind}: the default has no reason")
        if default.get("count") != len(rest):
            out.append(
                f"local {kind}: the default covers {default.get('count')} invariants and {len(rest)} are left "
                f"({', '.join(rest)}): a new invariant names a property or is marked local on purpose"
            )
    return out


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


def stop_properties() -> frozenset[str]:
    """The ``machine.property`` names the composed walk holds with the inputs that stop the run fed too (a property
    of the map marked ``with_stops``)."""
    return frozenset(
        str(item)
        for prop in mas_properties().values()
        if prop.get("with_stops")
        for item in prop.get("machine_properties") or []
    )


def _machine_property_problems(where: str, prop: dict) -> list[str]:
    """A property of a table names the properties of the machine specs that carry it, and each exists."""
    named = prop.get("machine_properties") or []
    if prop.get("level") != "machine":
        extra = [f"{where}: only a property of a table names machine_properties"] if named else []
        return extra + ([f"{where}: only a property of a table is walked with_stops"] if prop.get("with_stops") else [])
    if not named:
        return [f"{where}: a property of a table names the machine_properties that carry it"]
    from mas.runtime.machines.coupling import load_coupling

    tables = load_coupling("host").tables()
    out = []
    for item in named:
        machine, _, name = str(item).partition(".")
        if machine not in tables or name not in {p.name for p in tables[machine].properties}:
            out.append(f"{where}: {item} is not a property of a machine spec")
    return out


def _whole_mas_problems(where: str, prop: dict, assumptions: dict, used: set[str]) -> list[str]:
    """A property of the whole team names the invariants of the whole-MAS kit that check it (each with the mutant that
    breaks it) and the assumptions its guarantee rests on."""
    from mas.testkit.contracts import whole_mas as kit

    out = [
        f"{where}: whole_mas names {i}, which the whole-MAS kit does not have"
        for i in prop["whole_mas"]
        if i not in kit.INVARIANTS
    ]
    out += [
        f"{where}: {i} has no mutant that breaks it"
        for i in prop["whole_mas"]
        if i in kit.INVARIANTS and i not in kit.MUTANTS
    ]
    for a in prop.get("assumes") or []:
        if a not in assumptions:
            out.append(f"{where}: assumes {a!r}, which is not declared")
        used.add(str(a))
    if prop.get("level") != "mas":
        out.append(f"{where}: a whole-MAS check is a property of the MAS, not of a table")
    return out


def map_problems() -> list[str]:
    """What is wrong with ``mas_properties.yaml`` against the kits: a need names a kind and invariants that exist and an
    assumption that is declared and used; a property with no need is a gap with its reason; a property of a table
    names the kernel mutant that turns its invariants red."""
    out: list[str] = []
    data = mas_map()
    assumptions = data["assumptions"]
    for aid, a in assumptions.items():
        if a.get("level") not in EVIDENCE:
            out.append(f"assumption {aid}: level {a.get('level')!r} is not one of {list(EVIDENCE)}")
        if not a.get("statement") or not a.get("where"):
            out.append(f"assumption {aid}: it needs a statement and the place that checks or reviews it")
    used: set[str] = set()
    for pid, prop in data["properties"].items():
        where = f"mas property {pid}"
        if prop.get("level") not in LEVELS:
            out.append(f"{where}: level {prop.get('level')!r} is not one of {list(LEVELS)}")
        if not prop.get("statement"):
            out.append(f"{where}: no statement")
        needs = prop.get("needs") or []
        whole = prop.get("whole_mas") or []
        out += _whole_mas_problems(where, prop, assumptions, used) if whole else []
        if whole and (needs or prop.get("gap")):
            out.append(f"{where}: a whole-MAS check is the one thing that covers it: no needs and no gap beside it")
        elif not needs and not whole:
            if not prop.get("gap") or prop.get("gap_kind") not in GAP_KINDS:
                out.append(f"{where}: no invariant covers it, and no gap reason with a gap_kind says why")
        elif prop.get("gap"):
            out.append(f"{where}: has invariants and a gap reason")
        if prop.get("level") == "machine" and needs and not prop.get("mutant"):
            out.append(f"{where}: a property of a table must name the kernel mutant that turns its invariants red")
        out += _machine_property_problems(where, prop)
        if prop.get("level") != "machine" and prop.get("mutant"):
            out.append(f"{where}: only a property of a table has a kernel mutant")
        for need in needs:
            kind = need.get("kind")
            if kind not in kinds():
                out.append(f"{where}: kind {kind!r} has no contract")
                continue
            known = invariants_of(kind)
            out += [f"{where}: {kind} has no invariant {i}" for i in need.get("invariants") or [] if i not in known]
            if not need.get("invariants"):
                out.append(f"{where}: {kind} names no invariant")
            if need.get("assumes") not in assumptions:
                out.append(f"{where}: {kind} assumes {need.get('assumes')!r}, which is not declared")
            used.add(str(need.get("assumes")))
    out += [f"assumption {a} is made by no property" for a in assumptions if a not in used]
    return out + _local_problems()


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
    out += map_problems() + _machine_problems()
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
