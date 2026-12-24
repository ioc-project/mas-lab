#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Skill manifest spec reader — parse skill refs from an agent manifest dict.

This is the only place that knows about the agent manifest structure.
It reads ``spec.skills``, the key the manifest documents.

No runtime import is needed — this is pure dict parsing.
"""

from __future__ import annotations


def skill_refs_from_manifest(manifest: dict | None) -> list[str]:
    """Return the list of skill refs declared in the agent manifest spec.

    Reads ``spec.skills``.  Returns an empty list when no skills are declared.
    """
    if not manifest:
        return []
    spec = manifest.get("spec") or {}
    skills = spec.get("skills")
    if not skills:
        return []
    if isinstance(skills, list):
        return [text for item in skills if (text := _ref_text(item))]
    return []


def prompt_refs_from_manifest(manifest: dict | None) -> list[str]:
    """Return ``spec.prompts`` refs (same selector grammar as skills)."""
    if not manifest:
        return []
    prompts = (manifest.get("spec") or {}).get("prompts")
    if isinstance(prompts, list):
        return [text for item in prompts if (text := _ref_text(item))]
    return []


def _ref_text(item: object) -> str:
    if isinstance(item, dict):
        return str(item.get("ref") or item.get("name") or "").strip()
    return str(item or "").strip()
