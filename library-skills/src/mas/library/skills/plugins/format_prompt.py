#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""artifact_format plugin for a named prompt tree (PROMPT.md)."""

from __future__ import annotations

from pathlib import Path

from agentskills.parsing import parse_skill_frontmatter
from mas.runtime.catalog.errors import NotFound
from mas.runtime.catalog.text import cap_description
from mas.runtime.catalog.types import EntryInfo, Trust, TrustLevel


class PromptFormat:
    name = "prompt"

    def inspect(self, root: Path) -> EntryInfo:
        prompt_md = root / "PROMPT.md"
        if not prompt_md.is_file():
            raise NotFound(f"{root} has no PROMPT.md")
        meta, _body = parse_skill_frontmatter(prompt_md.read_text(encoding="utf-8"))
        name = str(meta.get("name") or root.name).strip()
        description = str(meta.get("description") or "").strip()
        return EntryInfo(
            name=name,
            kind="prompt",
            description=cap_description(description),
            trust=Trust(TrustLevel.NONE, "digest"),
        )
