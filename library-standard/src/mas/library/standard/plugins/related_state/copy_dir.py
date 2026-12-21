#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Directory copy adapter: saves a workspace as a content-hashed copy under the MAS cache."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from mas.runtime.contracts.related_state import RelatedStateRef

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


class CopyDirRelatedState:
    """Stores a full copy under ``cache / fingerprint``. Not for large trees."""

    name = "copy_dir"
    ignored: tuple[str, ...] = ()  # it leaves nothing out: every file under ``root`` is captured and restored

    def __init__(self, root: str | Path, cache: str | Path) -> None:
        self.root = Path(root)
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)

    def capture(self, session_id: str) -> RelatedStateRef:
        digest = _hash_tree(self.root)
        dest = self.cache / digest
        # Built beside the destination and renamed into place: a failure part-way never leaves a half copy under the
        # fingerprint (and never removes the copy a checkpoint already points at).
        stage = Path(tempfile.mkdtemp(prefix=".capture-", dir=self.cache))
        try:
            built = stage / "tree"
            if self.root.exists():
                shutil.copytree(self.root, built)
            else:
                built.mkdir()
            old = stage / "old"
            if dest.exists() or dest.is_symlink():
                os.rename(dest, old)
            try:
                os.rename(built, dest)
            except BaseException:
                if old.exists() and not dest.exists():
                    os.rename(old, dest)
                raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return RelatedStateRef(
            plugin=self.name,
            fingerprint=digest,
            locator=str(dest),
            adapter="copy_dir",
        )

    def restore(self, session_id: str, ref: RelatedStateRef) -> None:
        """Put back the copy this plugin made for ``ref``.

        The place to copy from is always ``cache / fingerprint``: the locator of a ref comes from a checkpoint
        file, so it is not trusted. A ref this plugin did not make (``ValueError``) or one whose copy is gone
        (``FileNotFoundError``) raises: returning quietly would let the caller go on in a workspace that is not
        the one it asked for. The workspace is left as it was.
        """
        if ref.plugin != self.name or ref.adapter != "copy_dir" or not _FINGERPRINT.fullmatch(ref.fingerprint or ""):
            raise ValueError(
                f"copy_dir cannot restore a ref it did not make (plugin={ref.plugin!r} adapter={ref.adapter!r}); "
                "the workspace is unchanged"
            )
        src = self.cache / ref.fingerprint
        if src.is_symlink():
            raise ValueError(
                f"copy_dir: the saved copy {ref.fingerprint[:12]} is a symlink; the workspace is unchanged"
            )
        if not src.is_dir():
            raise FileNotFoundError(
                f"copy_dir: no saved copy {ref.fingerprint[:12]} in {self.cache}; the workspace is unchanged"
            )
        self._swap_in(src)

    def _swap_in(self, src: Path) -> None:
        """Replace the workspace by a copy of ``src``: copy to a sibling, then swap, so a failure leaves it whole.

        A failure before the swap leaves the workspace as it was; a failure of the swap itself puts it back. Leftovers
        of an earlier failed attempt are cleared first, so restoring again finishes the job.
        """
        root = self.root
        staged = root.with_name(root.name + ".mas-new")
        old = root.with_name(root.name + ".mas-old")
        for leftover in (staged, old):
            if leftover.exists() or leftover.is_symlink():
                shutil.rmtree(leftover, ignore_errors=True)
        shutil.copytree(src, staged)
        had_root = root.exists()
        if had_root:
            os.rename(root, old)
        try:
            os.rename(staged, root)
        except BaseException:
            if had_root and old.exists() and not root.exists():
                os.rename(old, root)
            shutil.rmtree(staged, ignore_errors=True)
            raise
        if had_root:
            shutil.rmtree(old, ignore_errors=True)


def _hash_tree(root: Path) -> str:
    """Hash of the tree: each entry is its length-prefixed relative path, a kind byte and, for a file, its length
    and bytes, so no two different trees give the same stream (``a="bc"`` + ``ab="c"`` cannot collide) and an
    empty directory counts."""
    h = hashlib.sha256()
    if not root.exists():
        return h.hexdigest()
    for path in sorted(root.rglob("*")):
        is_dir = path.is_dir() and not path.is_symlink()
        if not (is_dir or path.is_file()):
            continue
        rel = str(path.relative_to(root)).encode()
        h.update(len(rel).to_bytes(8, "big") + rel)
        if is_dir:
            h.update(b"D")
            continue
        h.update(b"F" + path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()
