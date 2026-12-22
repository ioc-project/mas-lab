#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl compile POLICY``: a team policy compiled to the tables and wiring of every agent, or checked up to date.

The compiler is a ``policy_compiler`` plugin (``team``); this module reads the document, asks it for the files and
writes them (or compares them with what is on disk). Nothing is read but the document: no environment variable, no
setting."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mas.runtime.spec.yaml_errors import safe_yaml_load

FORMAT = "team-policy/v1"
SUMMARY = "team.yaml"
MAX_BYTES = 1_000_000


def team_policy(path: Path) -> Mapping[str, Any] | None:
    """The document at ``path`` when it is a team policy (``schema: team-policy/v1``), else ``None``."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        data = safe_yaml_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == FORMAT else None


def default_folder(policy: Path) -> Path:
    name = policy.name
    for suffix in (".yaml", ".yml"):
        name = name.removesuffix(suffix)
    return policy.with_name(name.removesuffix(".policy") + ".compiled")


def files_of(document: Mapping[str, Any]) -> dict[str, str]:
    """The files of the compiled team (``{relative path: text}``); ``ValueError`` names what is refused."""
    from mas.runtime.registry import get_registry

    variant = get_registry().resolve_by_type("policy_compiler", "team")
    if variant is None:
        raise ValueError("no policy compiler `team` is installed: pip install mas-lab-library-standard")
    return variant.load_class()().compile(dict(document))


def _inside(folder: Path, files: Mapping[str, str]) -> None:
    root = folder.resolve()
    for rel in files:
        if not (root / rel).resolve().is_relative_to(root):
            raise ValueError(f"{rel}: a compiled file stays inside {folder}")


def _previous(folder: Path) -> set[str]:
    """The files an earlier compilation wrote here, from its ``team.yaml``."""
    try:
        summary = safe_yaml_load((folder / SUMMARY).read_text(encoding="utf-8"))
        return {str(p) for p in (summary or {}).get("files", {})} | {SUMMARY}
    except (OSError, ValueError, AttributeError):
        return set()


def check(folder: Path, files: Mapping[str, str]) -> list[str]:
    """What is not as the compilation would write it: missing, changed and stale files (empty: up to date)."""
    _inside(folder, files)
    out = []
    for rel, text in files.items():
        target = folder / rel
        if not target.is_file():
            out.append(f"missing: {rel}")
        elif target.read_text(encoding="utf-8") != text:
            out.append(f"changed: {rel}")
    out += [f"stale: {rel}" for rel in sorted(_previous(folder) - set(files)) if (folder / rel).is_file()]
    return out


def write(folder: Path, files: Mapping[str, str]) -> list[Path]:
    """Write the files, and remove those an earlier compilation wrote that this one no longer does."""
    _inside(folder, files)
    for rel in sorted(_previous(folder) - set(files)):
        (folder / rel).unlink(missing_ok=True)
    written = []
    for rel, text in files.items():
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target)
    return written
