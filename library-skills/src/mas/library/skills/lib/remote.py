#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Register skill records from trees ctl already pulled. This library does not fetch."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentskills import SkillRecord, parse_skill_frontmatter
from agentskills.spec import prompt_refs_from_manifest, skill_refs_from_manifest


def has_remote_skill_refs(manifest: dict | None) -> bool:
    return any(str(ref).strip().startswith("@") for ref in skill_refs_from_manifest(manifest))


def register_pulled_records(registry: Any, items: list[Any]) -> list[SkillRecord]:
    """Register each pulled tree as a SkillRecord. *items* are ``MaterialisedArtifact`` from ctl."""
    records: list[SkillRecord] = []
    for item in items:
        root = Path(item.root)
        skill_md = root / "SKILL.md"
        if not skill_md.is_file():
            raise ValueError(f"@{item.library_id}/{item.name}: pulled tree has no SKILL.md")
        meta, _body = parse_skill_frontmatter(skill_md.read_text(encoding="utf-8"))
        name = str(meta.get("name") or item.name).strip()
        description = str(meta.get("description") or "").strip()
        allow = "true" if item.allow_scripts else "false"
        record = SkillRecord(
            name=name,
            description=description,
            path=skill_md,
            source_scope="remote",
            metadata=(
                ("digest", item.digest),
                ("library", item.library_id),
                ("version", item.version),
                ("allow_scripts", allow),
            ),
            allowed_tools=(),
        )
        registry.register(record)
        records.append(record)
    return records


def prompt_refs_to_pull(manifest: dict | None) -> list[str]:
    return [ref for ref in prompt_refs_from_manifest(manifest) if str(ref).strip().startswith("@")]
