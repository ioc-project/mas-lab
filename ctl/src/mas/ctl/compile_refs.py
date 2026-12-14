#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""File refs of a compiled document: where they point, from the folder the document is read in.

A ref such as ``../tools/calc.tool.yaml`` means something only next to the file that holds it. ``mas-ctl compile``
moves documents (a folder, a bundle, stdout), so it rewrites each relative file ref to reach the same file from the
new place. A library ref (``samples:tools/x.tool.yaml``) and an absolute path are portable and stay as they are.

An overlay is read from its own folder, so a tool ref it adds is relative to the overlay file. The merged agent is
read from the agent's folder: :func:`tag_overlay_tool_refs` marks such a ref when the overlay is loaded and
:func:`settle_overlay_tool_refs` rewrites it once the agent's folder is known.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

OVERLAY_DIR_KEY = "_overlay_dir"

# The places of an Agent document that hold a file path read from the agent's folder. ``*`` is any list index or key.
# Nothing else is rewritten: a ``ref`` key elsewhere (an infra or Control ref, a library ref) is not a file path here.
_AGENT_FILE_PATHS: tuple[tuple[str, ...], ...] = (
    ("spec", "tools", "*", "ref"),
    ("spec", "tools", "*", "module_path"),
    ("spec", "skills", "*", "ref"),
    ("spec", "context", "*", "ref"),
    ("spec", "context", "*", "*", "ref"),
    ("spec", "system_plugins", "*", "*", "templates", "*", "ref"),
)


def _matches(path: tuple[str, ...]) -> bool:
    return any(
        len(pattern) == len(path) and all(p == "*" or p == q for p, q in zip(pattern, path, strict=True))
        for pattern in _AGENT_FILE_PATHS
    )


def _is_relative_file_ref(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("./", "../")) and "{" not in value


def _moved_file(file: Path, target_dir: Path) -> str:
    target = os.path.relpath(file.resolve(), target_dir.resolve())
    return target if target.startswith(".") else f"./{target}"


def _moved(ref: str, source_dir: Path, target_dir: Path) -> str:
    return _moved_file(source_dir / ref, target_dir)


def rebase_file_refs(doc: Any, source_dir: Path, target_dir: Path) -> Any:
    """A copy of the Agent ``doc`` whose relative file refs reach the same files from ``target_dir``.

    Only the places listed in ``_AGENT_FILE_PATHS`` are read as file paths."""
    if source_dir.resolve() == target_dir.resolve():
        return copy.deepcopy(doc)

    def walk(node: Any, path: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            out = {}
            for key, value in node.items():
                here = (*path, str(key))
                if _is_relative_file_ref(value) and _matches(here):
                    out[key] = _moved(value, source_dir, target_dir)
                else:
                    out[key] = walk(value, here)
            return out
        if isinstance(node, list):
            return [walk(item, (*path, "*")) for item in node]
        return node

    return walk(doc, ())


def _tool_items(node: Any) -> list[list[Any]]:
    """The ``tools`` lists in an overlay patch: plain lists and ``$op`` ``add`` / ``replace`` lists, at any depth."""
    found: list[list[Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "tools" and isinstance(value, list):
                found.append(value)
            elif key == "tools" and isinstance(value, dict) and isinstance(value.get("$op"), dict):
                found.extend(v for op, v in value["$op"].items() if op in ("add", "replace") and isinstance(v, list))
            else:
                found.extend(_tool_items(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_tool_items(item))
    return found


def _project_root(folder: Path) -> Path | None:
    for base in (folder.resolve(), *folder.resolve().parents):
        if (base / ".git").exists():
            return base
    return None


def _read_from(ref: str, overlay_dir: Path) -> Path | None:
    """The file ``ref`` names from the overlay's folder, or None. A file outside the project (the folder holding
    ``.git``, when there is one) is not read as a ref."""
    candidate = (overlay_dir / ref).resolve()
    root = _project_root(overlay_dir)
    if root is not None and not candidate.is_relative_to(root):
        return None
    return candidate if candidate.exists() else None


def tag_overlay_tool_refs(overlay: dict[str, Any], overlay_dir: Path) -> dict[str, Any]:
    """The overlay with each relative tool ref it adds marked with the folder it is read from.

    The overlay does not know which agent it lands on, so :func:`settle_overlay_tool_refs` finishes the job when it
    does. A ref that names no file from the overlay's folder is left as written: the agent's folder may still
    resolve it."""
    out = copy.deepcopy(overlay)
    for items in _tool_items(out.get("spec")):
        for index, item in enumerate(items):
            ref = item.get("ref") if isinstance(item, dict) else None
            if _is_relative_file_ref(ref) and _read_from(ref, overlay_dir) is not None:
                items[index] = {**item, OVERLAY_DIR_KEY: str(overlay_dir)}
    return out


def settle_overlay_tool_refs(doc: dict[str, Any], agent_dir: Path | None) -> dict[str, Any]:
    """``doc`` with each tagged tool ref rewritten to reach its file from ``agent_dir``, and the tag removed.

    Without an ``agent_dir`` the ref stays as written."""
    tools = (doc.get("spec") or {}).get("tools")
    if not isinstance(tools, list) or not any(isinstance(t, dict) and OVERLAY_DIR_KEY in t for t in tools):
        return doc
    settled: list[Any] = []
    for item in tools:
        if isinstance(item, dict) and OVERLAY_DIR_KEY in item:
            item = dict(item)
            overlay_dir = Path(item.pop(OVERLAY_DIR_KEY))
            file = _read_from(str(item["ref"]), overlay_dir)
            if file is not None and agent_dir is not None:
                item["ref"] = _moved_file(file, agent_dir)
        settled.append(item)
    out = {**doc, "spec": {**doc["spec"], "tools": settled}}
    return out
