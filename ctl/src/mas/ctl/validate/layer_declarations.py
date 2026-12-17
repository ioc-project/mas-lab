#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What ``mas-ctl validate`` says about the ``provides`` / ``requires_below`` of a layer row of a library.

Declaring is optional: a layer that declares nothing is accepted and runs as before. Declared values are checked
(an error when they contradict the class or ask for a capability nothing provides), and a layer that declares nothing
but reads like it needs a layer below it gets a suggestion with the exact line to add.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
from collections.abc import Mapping, Sequence
from typing import Any


def _provided(rows: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """``{capability: [layer names]}``: the layers of this file and the installed ones."""
    from mas.runtime.layers.compose import layers_declaring

    out: dict[str, list[str]] = {}
    for name, value in layers_declaring("provides"):
        for cap in value if isinstance(value, list) else []:
            out.setdefault(str(cap), []).append(name)
    for row in rows:
        if row.get("type") == "layer":
            for cap in (row.get("attributes") or {}).get("provides") or []:
                out.setdefault(str(cap), []).append(str(row.get("name")))
    return {cap: sorted(set(names)) for cap, names in out.items()}


def _source(row: Mapping[str, Any]) -> str:
    module = str(row.get("module") or "")
    try:
        spec = importlib.util.find_spec(module)
        return open(spec.origin, encoding="utf-8").read() if spec and spec.origin else ""
    except (ImportError, ValueError, OSError):
        return ""


def _class_declared(row: Mapping[str, Any], attr: str) -> tuple[str, ...]:
    try:
        cls = getattr(importlib.import_module(str(row.get("module"))), str(row.get("class")))
    except (ImportError, AttributeError, TypeError):
        return ()
    value = cls.__dict__.get(attr) if hasattr(cls, "__dict__") else None
    return tuple(value) if isinstance(value, (list, tuple)) else ()


def layer_findings(row: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """``(level, message)`` for one layer row: ``error`` for a wrong declaration, ``warning`` for a suggestion."""
    if row.get("type") != "layer":
        return []
    name = f"layer {row.get('name')}"
    attrs = row.get("attributes") or {}
    provided = _provided(rows)
    out: list[tuple[str, str]] = []
    for attr in ("provides", "requires_below"):
        in_class = _class_declared(row, attr)
        if in_class and tuple(attrs.get(attr) or ()) not in ((), in_class):
            out.append(("error", f"{name}: the row says {attr}: {attrs[attr]} but the class says {list(in_class)}"))
    for kind in ("requires_below", "recommends_below"):
        for need in attrs.get(kind) or []:
            if need not in provided:
                out.append(("error", f"{name}: {kind} {need!r}, which no installed layer provides; fix the name"))
    if not {"provides", "requires_below", "recommends_below"} & attrs.keys():
        text = _source(row)
        for cap in sorted(provided):
            if provided[cap] != [row.get("name")] and re.search(
                rf"\b{re.escape(cap)} layer\b|lib\.{re.escape(cap)}\b", text
            ):
                out.append(
                    (
                        "warning",
                        f"{name}: no recommends_below declared; it mentions the {cap} layer. "
                        f"If it works better above one, add `recommends_below: [{cap}]` to its library.yaml row "
                        f"(use `requires_below` only if it cannot work without it; optional: the layer works as it is)",
                    )
                )
    return out
