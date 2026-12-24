#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Content-addressed artifact cache. Atomic writes, LRU, pins. Explicit path only."""

from __future__ import annotations

import fcntl
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mas.runtime.catalog.digest import bundle_digest, parse_digest
from mas.runtime.catalog.errors import DigestMismatch
from mas.runtime.catalog.paths import resolve_under


class ArtifactStore:
    """``root / library / kind / name / digest /`` trees. Mode 0700."""

    def __init__(self, root: Path, *, max_bytes: int = 50 * 1_048_576) -> None:
        self.root = Path(root)
        self.max_bytes = max_bytes
        self._pins: set[str] = set()

    def bundle_dir(self, library_id: str, kind: str, name: str, digest: str) -> Path:
        return self.root / _safe(library_id) / _safe(kind) / _safe(name) / parse_digest(digest).split(":", 1)[1]

    def get(self, library_id: str, kind: str, name: str, digest: str) -> Path | None:
        dest = self.bundle_dir(library_id, kind, name, digest)
        if dest.is_dir() and (dest / ".complete").is_file():
            self._touch(dest)
            computed = bundle_digest(dest)
            if computed != parse_digest(digest):
                shutil.rmtree(dest, ignore_errors=True)
                raise DigestMismatch(
                    f"cached {library_id}/{kind}/{name} digest {digest} does not match the files on disk; "
                    "delete the entry and pull again"
                )
            return dest
        return None

    def put(
        self,
        library_id: str,
        kind: str,
        name: str,
        digest: str,
        tree: Path,
    ) -> Path:
        dest = self.bundle_dir(library_id, kind, name, digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        with _bundle_lock(dest):
            if dest.is_dir() and (dest / ".complete").is_file():
                existing = self.get(library_id, kind, name, digest)
                if existing is not None:
                    return existing
            tmp = Path(tempfile.mkdtemp(prefix=".tmp-", dir=str(dest.parent)))
            try:
                for item in sorted(tree.resolve().rglob("*")):
                    if not item.is_file():
                        continue
                    rel = item.relative_to(tree.resolve()).as_posix()
                    target = resolve_under(tmp, rel)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, target)
                computed = bundle_digest(tmp)
                expected = parse_digest(digest)
                if computed != expected:
                    raise DigestMismatch(
                        f"library {library_id!r} {kind} {name!r}: computed {computed}, expected {expected}"
                    )
                (tmp / ".complete").write_text("1\n", encoding="utf-8")
                os.chmod(tmp, 0o700)
                if dest.exists():
                    if (dest / ".complete").is_file():
                        shutil.rmtree(tmp, ignore_errors=True)
                        existing = self.get(library_id, kind, name, digest)
                        if existing is not None:
                            return existing
                    shutil.rmtree(dest, ignore_errors=True)
                os.rename(tmp, dest)
            except Exception:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
        self._touch(dest)
        self.evict()
        return dest

    def pin(self, digest: str) -> None:
        self._pins.add(parse_digest(digest))

    def unpin(self, digest: str) -> None:
        self._pins.discard(parse_digest(digest))

    def evict(self) -> None:
        """Drop oldest unpinned complete trees until under max_bytes."""
        bundles = list(self._complete_bundles())
        total = sum(_dir_size(path) for path, _meta in bundles)
        if total <= self.max_bytes:
            return
        bundles.sort(key=lambda item: float(item[1].get("atime") or 0))
        for path, meta in bundles:
            digest = "sha256:" + path.name
            if digest in self._pins or meta.get("locked"):
                continue
            shutil.rmtree(path, ignore_errors=True)
            total -= int(meta.get("size") or _dir_size(path))
            if total <= self.max_bytes:
                return

    def _complete_bundles(self) -> list[tuple[Path, dict[str, Any]]]:
        out: list[tuple[Path, dict[str, Any]]] = []
        if not self.root.is_dir():
            return out
        for complete in self.root.rglob(".complete"):
            dest = complete.parent
            out.append((dest, {"atime": complete.stat().st_mtime, "size": _dir_size(dest)}))
        return out

    def _touch(self, dest: Path) -> None:
        marker = dest / ".complete"
        if marker.is_file():
            now = time.time()
            os.utime(marker, (now, now))


@contextmanager
def _bundle_lock(dest: Path):
    """One writer at a time for this digest. A complete dest is never deleted."""
    lock = dest.parent / f".lock-{dest.name}"
    with lock.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _safe(token: str) -> str:
    text = str(token or "").strip()
    if not text or text in {".", ".."} or "/" in text or "\\" in text:
        raise ValueError(f"cache path component {token!r} is not a single name")
    return text


def _dir_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
