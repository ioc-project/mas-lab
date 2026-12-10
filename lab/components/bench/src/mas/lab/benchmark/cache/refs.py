#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The references of a run-cache entry: which run folders use it.

A run folder (``<scenario>/item<N>/r<K>`` of a results folder) points at its entry with ``.run_ref``
(the run hash) and a ``traces`` link. The entry keeps one file per run folder that uses it, in
``<entry>/refs/``: the name is a digest of the run folder's path, the content its path (relative to
``refs/``, so the cache holds no host path) and its kind.

- A ref is live while its run folder exists and does not point at another entry. A dead ref is
  deleted when it is read.
- An entry is removed only when it has no live ref.
- A ref of kind ``frozen`` (``mas-lab benchmark freeze``) is a run kept as a good one: ``benchmark
  run`` keeps it as a hit even with ``--force`` or a changed run hash, and nothing replaces or
  removes it or its entry. ``unfreeze`` turns it back into a plain ref.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from mas.lab.benchmark.execution.completeness import load_result_file, result_file_is_complete

logger = logging.getLogger(__name__)

REFS = "refs"
REF, FROZEN = "ref", "frozen"
_RUN = re.compile(r"^r\d+$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _cache_root(trace_cache: Optional[Path]) -> Path:
    if trace_cache is not None:
        return Path(trace_cache)
    from mas.lab.paths import trace_cache as _default

    return _default()


def run_dirs(results_dir: Path) -> list[Path]:
    """The run folders of a results folder, a scenario folder, an item folder, or a run folder itself."""
    root = Path(results_dir)
    if _RUN.match(root.name) and root.parent.name.startswith("item"):
        return [root]
    return sorted(p for p in root.rglob("r*") if p.is_dir() and _RUN.match(p.name) and p.parent.name.startswith("item"))


def entry_of(run_dir: Path, trace_cache: Optional[Path] = None) -> Optional[Path]:
    """The entry a run folder points at: its ``traces`` link, else ``.run_ref`` in *trace_cache*."""
    run_dir = Path(run_dir)
    traces = run_dir / "traces"
    if traces.is_symlink():
        return traces.resolve().parent
    try:
        name = (run_dir / ".run_ref").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return _cache_root(trace_cache) / name if name else None


def _ref_file(entry: Path, run_dir: Path) -> Path:
    return Path(entry) / REFS / hashlib.sha256(str(Path(run_dir).resolve()).encode()).hexdigest()[:16]


def _kind(entry: Path, run_dir: Path) -> Optional[str]:
    try:
        return json.loads(_ref_file(entry, run_dir).read_text(encoding="utf-8")).get("kind")
    except (OSError, ValueError, AttributeError):
        return None


def add_ref(run_dir: Path, entry: Path, kind: Optional[str] = None) -> None:
    """Record that *run_dir* uses *entry*. ``kind=None`` keeps a ref already recorded, else writes a plain one."""
    if kind is None and _kind(entry, run_dir) is not None:
        return
    ref = _ref_file(entry, run_dir)
    ref.parent.mkdir(parents=True, exist_ok=True)
    where = os.path.relpath(Path(run_dir).resolve(), ref.parent.resolve())
    tmp = ref.with_name(f".{ref.name}.{uuid.uuid4().hex}")  # dot files are not refs
    tmp.write_text(json.dumps({"run_dir": where, "kind": kind or REF, "at": _now()}), encoding="utf-8")
    os.replace(tmp, ref)  # atomic: a reader sees the old ref or the new one


def drop_ref(run_dir: Path, entry: Optional[Path]) -> None:
    if entry is not None:
        _ref_file(entry, run_dir).unlink(missing_ok=True)


def live_refs(entry: Path) -> dict[Path, str]:
    """The live refs of *entry* (run folder -> kind). Dead refs are deleted."""
    entry = Path(entry)
    folder = entry / REFS
    live: dict[Path, str] = {}
    if not folder.is_dir():
        return live
    for ref in folder.iterdir():
        if ref.name.startswith("."):
            continue
        try:
            data = json.loads(ref.read_text(encoding="utf-8"))
            run_dir = Path(os.path.normpath(folder.resolve() / data["run_dir"]))
        except (OSError, ValueError, KeyError, TypeError):
            data, run_dir = {}, None
        if run_dir is not None and run_dir.is_dir():
            points_at = entry_of(run_dir, entry.parent)
            if points_at is None or points_at.name == entry.name:  # no pointer yet: a run is linking it
                live[run_dir] = data.get("kind") or REF
                continue
        ref.unlink(missing_ok=True)
    return live


def link_run(run_dir: Path, entry: Path) -> None:
    """Point *run_dir* at *entry* (``.run_ref`` and a ``traces`` link) and record its ref in the entry."""
    run_dir, entry = Path(run_dir), Path(entry)
    old = entry_of(run_dir, entry.parent)
    if old is not None and old.name != entry.name:
        drop_ref(run_dir, old)
    traces = entry / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    add_ref(run_dir, entry)  # before the pointer: a missing pointer keeps the ref live
    link = run_dir / "traces"
    if link.is_symlink() and link.resolve() != traces.resolve():
        link.unlink()
    if not link.exists() and not link.is_symlink():
        try:
            link.symlink_to(os.path.relpath(traces.resolve(), run_dir.resolve()))
        except OSError:
            logger.debug("symlink to the run cache failed; .run_ref points at the entry", exc_info=True)
    (run_dir / ".run_ref").write_text(entry.name + "\n", encoding="utf-8")


def empty_entry(entry: Path) -> None:
    """Delete what *entry* holds except its refs: a live run then writes the whole entry again."""
    entry = Path(entry)
    entry.mkdir(parents=True, exist_ok=True)
    for child in entry.iterdir():
        if child.name == REFS:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def is_frozen(run_dir: Path, trace_cache: Optional[Path] = None) -> bool:
    entry = entry_of(run_dir, trace_cache)
    return entry is not None and _kind(entry, run_dir) == FROZEN


def entry_is_frozen(entry: Path) -> bool:
    return FROZEN in live_refs(entry).values()


def holds_frozen(path: Path, trace_cache: Optional[Path] = None) -> bool:
    """True when *path* is a frozen run folder or has one below it."""
    return any(is_frozen(run_dir, trace_cache) for run_dir in run_dirs(path))


def entry_is_complete(entry: Optional[Path]) -> bool:
    if entry is None:
        return False
    events = entry / "traces" / "events.jsonl"
    return events.is_file() and events.stat().st_size > 0 and result_file_is_complete(entry / "result.json")


def frozen_entry(run_dir: Path, trace_cache: Optional[Path] = None) -> Optional[Path]:
    """The entry of a frozen run folder, when it is complete; ``None`` otherwise (warns on a broken one)."""
    if not is_frozen(run_dir, trace_cache):
        return None
    entry = entry_of(run_dir, trace_cache)
    if not entry_is_complete(entry):
        logger.warning("frozen run %s: its run-cache entry %s is missing or incomplete; it runs again", run_dir, entry)
        return None
    return entry


def freeze(run_dir: Path, trace_cache: Optional[Path] = None) -> str:
    """Freeze one run folder. Returns ``frozen``, ``already`` or why it was not frozen."""
    if is_frozen(run_dir, trace_cache):
        return "already"
    entry = entry_of(run_dir, trace_cache)
    if entry is None:
        return "no run-cache entry"
    if (load_result_file(entry / "result.json") or {}).get("status") != "ok":
        return "the run did not finish ok"
    if not entry_is_complete(entry):
        return "no complete run-cache entry"
    add_ref(run_dir, entry, FROZEN)
    return "frozen"


def unfreeze(run_dir: Path, trace_cache: Optional[Path] = None) -> bool:
    """Turn the frozen ref of one run folder back into a plain ref. False when it was not frozen."""
    if not is_frozen(run_dir, trace_cache):
        return False
    add_ref(run_dir, entry_of(run_dir, trace_cache), REF)
    return True


def remove_runs(
    runs: Iterable[Path],
    trace_cache: Optional[Path] = None,
    *,
    entries: bool = True,
    dry_run: bool = False,
) -> list[Path]:
    """Delete run folders (a frozen one is kept) and, with *entries*, each entry left with no live ref.

    Returns the entries removed (with *dry_run*, those that would be).
    """
    gone = [Path(r) for r in runs if Path(r).is_dir() and not is_frozen(r, trace_cache)]
    used = {e for r in gone if (e := entry_of(r, trace_cache)) is not None and e.is_dir()}
    if dry_run:
        names = {r.resolve() for r in gone}
        return sorted(e for e in used if entries and not set(live_refs(e)) - names)
    for run_dir in gone:
        drop_ref(run_dir, entry_of(run_dir, trace_cache))
        shutil.rmtree(run_dir)
    removed = sorted(e for e in used if entries and not live_refs(e))
    for entry in removed:
        shutil.rmtree(entry)
    return removed


def remove_unfrozen(path: Path, trace_cache: Optional[Path] = None) -> None:
    """Delete *path*, keeping each frozen run folder below it (and the folders that lead to it)."""
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
        return
    if not holds_frozen(path, trace_cache):
        remove_runs(run_dirs(path), trace_cache, entries=False)
        shutil.rmtree(path, ignore_errors=True)
        return
    if is_frozen(path, trace_cache):
        return
    for child in path.iterdir():
        remove_unfrozen(child, trace_cache)
