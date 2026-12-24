#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""File and bundle digests. Always computed locally; a source digest must match."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from mas.runtime.catalog.paths import iter_tree_files, normalised_path
from mas.runtime.catalog.types import FileEntry

_HEX = 64


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def parse_digest(text: str) -> str:
    raw = str(text or "").strip().lower()
    if raw.startswith("sha256:"):
        hex_part = raw[7:]
    else:
        hex_part = raw
    if len(hex_part) != _HEX or any(ch not in "0123456789abcdef" for ch in hex_part):
        raise ValueError("digest must be sha256: followed by 64 hex digits")
    return "sha256:" + hex_part


def file_manifest(root: Path) -> tuple[FileEntry, ...]:
    """Sorted (path, size, digest, executable) of a tree already on disk."""
    entries: list[FileEntry] = []
    for rel, full in iter_tree_files(root):
        data_digest = sha256_file(full)
        executable = full.is_file() and (full.stat().st_mode & 0o111) != 0
        entries.append(FileEntry(path=rel, size=full.stat().st_size, digest=data_digest, executable=executable))
    entries.sort(key=lambda item: item.path)
    return tuple(entries)


def bundle_digest(files: Iterable[FileEntry] | Path) -> str:
    """sha256 over the sorted (path, file digest, executable) list."""
    if isinstance(files, Path):
        items = file_manifest(files)
    else:
        items = tuple(sorted(files, key=lambda item: item.path))
    material = hashlib.sha256()
    for item in items:
        path = normalised_path(item.path)
        flag = "1" if item.executable else "0"
        material.update(f"{path}\0{item.digest}\0{flag}\n".encode())
    return "sha256:" + material.hexdigest()
