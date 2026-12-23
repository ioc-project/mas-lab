#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Path safety for fetched trees. One normalised posix path per file; no escapes."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath

from mas.runtime.catalog.errors import PathUnsafe

_MAX_PATH = 4096
_MAX_COMPONENT = 255


def normalised_path(raw: str) -> str:
    """Relative posix path with ``/``, no ``..``, no NUL, no drive letter."""
    text = str(raw or "")
    if not text or text.endswith(" ") or text != text.strip():
        raise PathUnsafe(f"path {raw!r} is empty or padded")
    if "\x00" in text:
        raise PathUnsafe("path contains a NUL")
    if len(text) > _MAX_PATH:
        raise PathUnsafe("path is longer than 4096 bytes")
    if "\\" in text:
        raise PathUnsafe(f"path {raw!r} uses a backslash; write posix /")
    posix = PurePosixPath(text)
    windows = PureWindowsPath(text)
    if posix.is_absolute() or windows.is_absolute() or posix.anchor or windows.anchor:
        raise PathUnsafe(f"path {raw!r} is absolute")
    if windows.drive:
        raise PathUnsafe(f"path {raw!r} has a drive letter")
    parts: list[str] = []
    for part in posix.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise PathUnsafe(f"path {raw!r} climbs out of the tree")
        if len(part) > _MAX_COMPONENT:
            raise PathUnsafe(f"path component {part!r} is longer than 255 bytes")
        parts.append(part)
    if not parts:
        raise PathUnsafe(f"path {raw!r} is empty after normalisation")
    return "/".join(parts)


def check_manifest_paths(paths: list[str] | tuple[str, ...]) -> list[str]:
    """Normalise every path; refuse a case-fold collision."""
    seen: dict[str, str] = {}
    out: list[str] = []
    for raw in paths:
        path = normalised_path(raw)
        key = path.casefold()
        previous = seen.get(key)
        if previous is not None and previous != path:
            raise PathUnsafe(f"paths {previous!r} and {path!r} collide on a case-insensitive volume")
        if key not in seen:
            seen[key] = path
            out.append(path)
        elif seen[key] != path:
            raise PathUnsafe(f"paths {seen[key]!r} and {path!r} collide on a case-insensitive volume")
    return out


def resolve_under(root: Path, rel: str) -> Path:
    """Join *rel* under *root*; refuse a result outside *root*."""
    path = normalised_path(rel)
    base = root.resolve()
    full = (base / path).resolve()
    try:
        full.relative_to(base)
    except ValueError:
        raise PathUnsafe(f"path {rel!r} leaves the tree") from None
    return full


def iter_tree_files(root: Path) -> Iterator[tuple[str, Path]]:
    """Yield (relative posix path, absolute path) for regular files only. Symlinks are refused."""
    base = root.resolve()
    if not base.is_dir():
        return
    for item in sorted(base.rglob("*")):
        if item.is_symlink():
            raise PathUnsafe(f"symlink {item} is not allowed in an artifact tree")
        if not item.is_file():
            continue
        if item.name == ".complete" and item.parent == base:
            continue
        rel = item.resolve().relative_to(base).as_posix()
        yield normalised_path(rel), item
