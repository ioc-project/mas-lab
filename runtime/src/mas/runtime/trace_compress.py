#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compress trace files that are already on disk, one file at a time.

A file is rewritten with :class:`mas.runtime.trace_io.TraceWriter` (large values
once, zstd) into a hidden temporary file next to it. The temporary file is read
back and compared record by record with the original. Only then does it replace
the original, in one atomic rename. So there is never a second full copy (the
temporary file is the small one), an interrupt leaves the original untouched,
and a second run skips files that are already compressed.
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from mas.runtime.trace_io import DEFAULT_LEVEL, TraceWriter, is_zstd, read_events

_TMP_SUFFIX = ".compressing"
_FRAME_BYTES = 8 * 1024 * 1024


@dataclass
class CompressReport:
    compressed: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    bytes_before: int = 0
    bytes_after: int = 0

    @property
    def saved(self) -> int:
        return self.bytes_before - self.bytes_after

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1


def trace_files(root: Path) -> Iterator[Path]:
    """``events.jsonl`` files and the files of a ``streams/`` folder under *root* (symlinks are not followed)."""
    if root.is_file():
        yield root
        return
    for folder, _dirs, names in os.walk(root):
        in_streams = Path(folder).name == "streams"
        for name in sorted(names):
            if name.endswith(_TMP_SUFFIX):
                continue
            if name == "events.jsonl" or (in_streams and name.endswith(".jsonl")):
                yield Path(folder) / name


def _tmp_of(path: Path) -> Path:
    return path.with_name(f".{path.name}{_TMP_SUFFIX}")


def _same_records(original: Path, packed: Path) -> bool:
    with open(original, encoding="utf-8") as src:
        mine = (json.loads(line) for line in src if line.strip())
        return all(a == b for a, b in zip(mine, read_events(packed), strict=True))


def _compress_file(path: Path, *, level: int, dry_run: bool) -> tuple[int, int]:
    folder = path.parent
    folder_mode = folder.stat().st_mode
    if not os.access(folder, os.W_OK):  # a frozen run's folder is read-only: open it for the swap only
        os.chmod(folder, folder_mode | stat.S_IWUSR)
    try:
        return _compress_in_folder(path, level=level, dry_run=dry_run)
    finally:
        os.chmod(folder, stat.S_IMODE(folder_mode))


def _compress_in_folder(path: Path, *, level: int, dry_run: bool) -> tuple[int, int]:
    tmp = _tmp_of(path)
    tmp.unlink(missing_ok=True)
    try:
        writer = TraceWriter(tmp, level=level, frame_bytes=_FRAME_BYTES)
        with open(path, encoding="utf-8") as src:
            for line in src:
                if line.strip():
                    rec = json.loads(line)
                    writer.write(rec, into="body" if "stream_id" in rec and "body" in rec else None)
        writer.close()
        if dry_run:
            return path.stat().st_size, tmp.stat().st_size
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        if not _same_records(path, tmp):
            raise ValueError("the compressed file does not read back as the original")
        info = path.stat()
        before, after = info.st_size, tmp.stat().st_size
        os.chmod(tmp, stat.S_IMODE(info.st_mode))  # a frozen file stays read-only
        os.utime(tmp, ns=(info.st_atime_ns, info.st_mtime_ns))
        os.replace(tmp, path)
        return before, after
    finally:
        tmp.unlink(missing_ok=True)


def compress_tree(
    root: str | Path,
    *,
    level: int = DEFAULT_LEVEL,
    dry_run: bool = False,
    min_age: float = 120.0,
    on_file: Callable[[Path, str], None] | None = None,
) -> CompressReport:
    """Compress every trace file under *root*. A file written in the last ``min_age`` seconds counts as in use."""
    report = CompressReport()
    note = on_file or (lambda _path, _what: None)
    for path in trace_files(Path(root)):
        if path.is_symlink():
            report.skip("link")
        elif is_zstd(path):
            report.skip("already compressed")
        elif time.time() - path.stat().st_mtime < min_age:
            report.skip("written in the last %d s" % min_age)
        else:
            try:
                before, after = _compress_file(path, level=level, dry_run=dry_run)
            except (ValueError, OSError) as exc:  # not JSON lines, or did not read back, or no space
                report.skip("failed")
                note(path, f"left as it was: {exc}")
                continue
            report.compressed += 1
            report.bytes_before += before
            report.bytes_after += after
            note(path, f"{before} -> {after} bytes")
    return report
