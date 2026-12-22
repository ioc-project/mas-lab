#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool references of a manifest: a ``spec.tools`` entry named by ``ref`` is read from the file it points at, and the
tools an agent's spec turned off."""

from __future__ import annotations

import copy
import logging
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)


def _looks_like_scheme_ref(ref: str) -> bool:
    if ref.startswith(("/", "\\")):
        return False
    scheme, sep, _ = ref.partition(":")
    return bool(sep and scheme and "/" not in scheme and "\\" not in scheme)


def _tool_ref_path(ref: str, base_dir: Path) -> Path | None:
    from mas.runtime.package_refs import resolve_path_ref

    root = base_dir.resolve()
    try:
        if ref.startswith("pkg://") or _looks_like_scheme_ref(ref):
            path = resolve_path_ref(ref, root).resolve()
        else:
            path = (root / ref).resolve()
            path.relative_to(root)
    except LookupError:
        raise
    except (ValueError, ModuleNotFoundError) as exc:
        logger.debug("tool ref %r not resolved: %s", ref, exc)
        return None
    except OSError as exc:
        logger.warning("tool ref %r I/O error: %s", ref, exc)
        return None
    except Exception as exc:
        logger.warning("tool ref %r unexpected error: %s", ref, exc)
        return None
    return path if path.is_file() else None


def tool_name_from_ref(ref: str, *, base_dir: Path | None) -> str | None:
    if not ref or not base_dir or (path := _tool_ref_path(ref, base_dir)) is None:
        return None
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    if not isinstance(doc, dict):
        return None
    name = (doc.get("metadata") or {}).get("name")
    return str(name) if name else None


def resolve_manifest_tool_refs(
    manifest: dict[str, Any],
    base_dir: Path | None,
    *,
    inplace: bool = False,
) -> dict[str, Any]:
    """Expand ``spec.tools[].ref`` entries to logical tool names."""
    if not base_dir:
        return manifest
    tools = (manifest.get("spec") or {}).get("tools")
    if not isinstance(tools, list):
        return manifest
    resolved: list[Any] = []
    changed = False
    for item in tools:
        if isinstance(item, dict) and item.get("ref") and not (item.get("name") or item.get("id")):
            if name := tool_entry_name(item, base_dir=base_dir):
                resolved.append({**item, "name": name})
                changed = True
                continue
        if inplace:
            resolved.append(item)
        else:
            resolved.append(copy.deepcopy(item) if isinstance(item, dict) else item)
    if not changed:
        return manifest
    if inplace:
        manifest.setdefault("spec", {})["tools"] = resolved
        return manifest
    out = {k: v for k, v in manifest.items() if k != "spec"}
    spec_out = dict(manifest.get("spec") or {})
    spec_out["tools"] = resolved
    out["spec"] = spec_out
    return out


def tool_entry_name(item: Any, *, base_dir: Path | None = None) -> str | None:
    """Resolved logical name for a ``spec.tools`` entry (string, ref, or inline dict)."""
    if isinstance(item, str):
        return item or None
    if not isinstance(item, dict):
        return None
    if n := item.get("name") or item.get("id"):
        return str(n)
    ref = item.get("ref")
    return tool_name_from_ref(ref, base_dir=base_dir) if isinstance(ref, str) and ref and base_dir else None


def tools_with_resolved_names(tools: list[Any], base_dir: Path) -> list[Any]:
    """Return a copy of *tools* with ``ref`` entries annotated by logical ``name``."""
    if not tools:
        return []
    scratch = {"spec": {"tools": copy.deepcopy(tools)}}
    resolve_manifest_tool_refs(scratch, base_dir, inplace=True)
    return list(scratch["spec"]["tools"])


def disabled_tool_names(spec: dict[str, Any] | None) -> frozenset[str]:
    names: set[str] = set()
    for tool in (spec or {}).get("tools") or []:
        if isinstance(tool, dict) and tool.get("enabled") is False:
            name = str(tool.get("name") or "").strip()
            if name:
                names.add(name)
    return frozenset(names)
