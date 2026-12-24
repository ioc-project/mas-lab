#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Static JSON index of named artifacts. Schema mas.http-index/v1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mas.runtime.catalog.digest import bundle_digest, file_manifest
from mas.runtime.catalog.types import Trust, TrustLevel

SCHEMA = "mas.http-index/v1"
INDEX_NAME = "index.json"


def build_index(root: Path) -> dict[str, Any]:
    """Walk *root* for skill (SKILL.md) and prompt (PROMPT.md) folders."""
    entries: list[dict[str, Any]] = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        folder = skill_md.parent
        rel = folder.relative_to(root).as_posix()
        name = folder.name
        files = file_manifest(folder)
        digest = bundle_digest(files)
        entries.append(
            {
                "name": name,
                "kind": "skill",
                "version": _version_from_frontmatter(skill_md) or digest,
                "description": _description_from_frontmatter(skill_md),
                "url": f"{rel}/",
                "digest": digest,
                "size": sum(item.size for item in files),
                "trust": {"level": TrustLevel.NONE.value, "evidence": "digest"},
                "files": [
                    {"path": item.path, "size": item.size, "digest": item.digest, "executable": item.executable}
                    for item in files
                ],
            }
        )
    for prompt_md in sorted(root.rglob("PROMPT.md")):
        folder = prompt_md.parent
        if (folder / "SKILL.md").is_file():
            continue
        rel = folder.relative_to(root).as_posix()
        files = file_manifest(folder)
        digest = bundle_digest(files)
        entries.append(
            {
                "name": folder.name,
                "kind": "prompt",
                "version": digest,
                "description": _description_from_frontmatter(prompt_md),
                "url": f"{rel}/",
                "digest": digest,
                "size": sum(item.size for item in files),
                "trust": {"level": TrustLevel.NONE.value, "evidence": "digest"},
                "files": [
                    {"path": item.path, "size": item.size, "digest": item.digest, "executable": item.executable}
                    for item in files
                ],
            }
        )
    return {"schema": SCHEMA, "entries": entries}


def write_index(root: Path) -> Path:
    document = build_index(root)
    dest = root / INDEX_NAME
    dest.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest


def load_index(data: dict[str, Any] | str | bytes) -> list[dict[str, Any]]:
    if isinstance(data, (str, bytes)):
        document = json.loads(data)
    else:
        document = data
    if not isinstance(document, dict):
        return []
    rows = document.get("entries") or []
    return [row for row in rows if isinstance(row, dict)]


def trust_of(row: dict[str, Any]) -> Trust:
    _raw = row.get("trust")
    raw: dict[str, Any] = _raw if isinstance(_raw, dict) else {}
    level = str(raw.get("level") or TrustLevel.NONE.value)
    try:
        parsed = TrustLevel(level)
    except ValueError:
        parsed = TrustLevel.NONE
    return Trust(parsed, str(raw.get("evidence") or "digest"))


def _frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    try:
        from mas.runtime.spec.yaml_errors import safe_yaml_load

        data = safe_yaml_load(text[3:end]) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _description_from_frontmatter(path: Path) -> str:
    return str(_frontmatter(path).get("description") or "")


def _version_from_frontmatter(path: Path) -> str:
    meta = _frontmatter(path)
    _version = meta.get("metadata")
    version: dict[str, Any] = _version if isinstance(_version, dict) else {}
    return str(version.get("version") or meta.get("version") or "")
