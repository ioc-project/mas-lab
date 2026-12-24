#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Report locked / unlocked / updated-upstream / digest-mismatch for remote refs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mas.ctl.library.lock import lock_path, read_lock
from mas.runtime.catalog.ref import parse_ref
from mas.runtime.catalog.selector import Selector


@dataclass(frozen=True)
class LibraryState:
    ref: str
    state: str  # locked | unlocked | updated-upstream | digest-mismatch | unreachable
    detail: str = ""


def skill_texts(manifest: dict[str, Any]) -> list[str]:
    _spec = manifest.get("spec")
    spec: dict[str, Any] = _spec if isinstance(_spec, dict) else {}
    out: list[str] = []
    for key in ("skills", "prompts"):
        rows = spec.get(key) or []
        if not isinstance(rows, list):
            continue
        for item in rows:
            if isinstance(item, str) and item.strip().startswith("@"):
                out.append(item.strip())
            elif isinstance(item, dict):
                text = str(item.get("ref") or item.get("name") or "").strip()
                if text.startswith("@"):
                    out.append(text)
    return out


def report_states(
    *,
    refs: list[str],
    configs: list[Any],
    workspace: Path,
    check_updates: bool,
    offline: bool,
    strict: bool,
) -> list[LibraryState]:
    lock = read_lock(lock_path(workspace))
    by_id = {config.id: config for config in configs}
    out: list[LibraryState] = []
    for raw in refs:
        try:
            parsed = parse_ref(raw)
        except ValueError as exc:
            out.append(LibraryState(raw, "unlocked", str(exc)))
            continue
        if not parsed.source:
            continue
        pinned = lock.find(parsed.source, "skill", parsed.name, str(parsed.selector))
        if pinned is None:
            pinned = lock.find(parsed.source, "prompt", parsed.name, str(parsed.selector))
        if pinned is None:
            out.append(LibraryState(raw, "unlocked", "no mas.lock.yaml entry; run mas-ctl library pull"))
            continue
        if not check_updates or offline:
            out.append(LibraryState(raw, "locked", pinned.digest))
            continue
        config = by_id.get(parsed.source)
        if config is None:
            out.append(LibraryState(raw, "unlocked", f"unknown library {parsed.source}"))
            continue
        try:
            from mas.runtime.catalog.plugins import catalog_source

            source = catalog_source(config)
            resolved = source.resolve(
                "skill" if pinned.kind == "skill" else pinned.kind, parsed.name, Selector.parse(pinned.selector)
            )
            if source.changed(resolved) or resolved.digest != pinned.digest:
                if pinned.selector.startswith("sha256:") or pinned.selector.startswith("sha256"):
                    out.append(LibraryState(raw, "digest-mismatch", f"lock {pinned.digest} source {resolved.digest}"))
                else:
                    out.append(LibraryState(raw, "updated-upstream", f"{pinned.digest} -> {resolved.digest}"))
            else:
                out.append(LibraryState(raw, "locked", pinned.digest))
        except Exception as exc:
            out.append(LibraryState(raw, "unreachable", str(exc)))
    return out


def is_error(state: LibraryState, *, strict: bool) -> bool:
    if state.state in {"digest-mismatch"}:
        return True
    if strict and state.state in {"updated-upstream", "unlocked"}:
        return True
    return False
