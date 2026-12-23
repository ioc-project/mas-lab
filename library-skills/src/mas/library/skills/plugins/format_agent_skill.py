#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""artifact_format plugin for an Agent Skills (SKILL.md) folder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentskills.parsing import parse_skill_frontmatter
from mas.runtime.catalog.errors import NotFound
from mas.runtime.catalog.text import cap_description
from mas.runtime.catalog.types import EntryInfo, Trust, TrustLevel


class AgentSkillFormat:
    name = "agent-skill"

    def inspect(self, root: Path) -> EntryInfo:
        skill_md = root / "SKILL.md"
        if not skill_md.is_file():
            raise NotFound(f"{root} has no SKILL.md")
        meta, _body = parse_skill_frontmatter(skill_md.read_text(encoding="utf-8"))
        name = str(meta.get("name") or "").strip()
        description = str(meta.get("description") or "").strip()
        if not name or not description:
            raise NotFound(f"{skill_md} frontmatter needs name and description")
        _extra = meta.get("metadata")
        extra: dict[str, Any] = _extra if isinstance(_extra, dict) else {}
        version = str(extra.get("version") or "")
        return EntryInfo(
            name=name,
            kind="skill",
            versions=(version,) if version else (),
            latest=version,
            description=cap_description(description),
            trust=Trust(TrustLevel.NONE, "digest"),
        )
