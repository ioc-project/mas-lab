#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Normalize overlay documents to mas/v1 kind: Overlay before validate/merge."""

from __future__ import annotations

from typing import Any


def normalize_overlay(data: dict[str, Any], *, name: str = "overlay") -> dict[str, Any]:
    """Normalize legacy and canonical overlays to ``mas/v1`` ``Overlay`` shape.

    The overlay schema has checked the document as written; this only folds the legacy spec keys into
    ``spec.patch`` and fills the envelope.
    """
    out = dict(data)
    out["apiVersion"] = "mas/v1"

    md = out.get("metadata") or {}
    md_name = md.get("name") or md.get("id") or name
    md_desc = md.get("description", "")
    out["metadata"] = {"name": str(md_name), "description": str(md_desc)}

    spec = out["spec"]
    target = spec.get("target") or {}
    patch = spec.get("patch") or {}
    overrides = spec.get("overrides", [])
    control = spec.get("control")

    # Fold legacy top-level spec keys into patch if they are not already present.
    # spec.control is a list of Control refs this overlay attaches, not an agent patch.
    for k, v in spec.items():
        if k in {"target", "patch", "overrides", "control"}:
            continue
        patch.setdefault(k, v)

    # Coerce legacy MAS-level design_pattern to moderator agent patch.
    if target.get("kind") == "MAS" and "design_pattern" in patch:
        agents = patch.get("agents") or {}
        mod = agents.get("moderator") or {}
        mod.setdefault("design_pattern", patch.get("design_pattern"))
        agents["moderator"] = mod
        patch["agents"] = agents
        patch.pop("design_pattern", None)

    # Preserve unsupported legacy fields as extension fields for strict schema.
    for legacy_key in ("plugins",):
        if legacy_key in patch:
            patch[f"x-{legacy_key}"] = patch.pop(legacy_key)

    out["spec"] = {"target": target, "patch": patch}
    if overrides:
        out["spec"]["overrides"] = list(overrides)
    if control is not None:
        out["spec"]["control"] = list(control)
    return out
