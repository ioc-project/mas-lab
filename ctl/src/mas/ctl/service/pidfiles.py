#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one pidfile layout, and the reaper that reads it.

A running service leaves ``<root>/<scope>/<name>.json``: for a process its pid, group, command and the
command's digest, for a compose project its project name. Every record also names the process that started
it (``owner_pid``).

:func:`reap_leftovers` (called at the start of a batch, and by ``mas-ctl service reap``) stops what an earlier
run left behind: a process group only while its pid still runs the recorded command (so a recycled pid is
never signalled), a compose project with ``docker compose -p <project> down``. A record whose owner is still
alive belongs to a run in progress and is skipped, unless ``force``. The
older ``<dir>/<name>.pid`` layout (``pid pgid [json command]``) is read for one release.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from mas.ctl.service.procs import command_digest, command_of, compose_down, pid_alive, same_command, stop_group

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Record:
    """One service an earlier process started, as its pidfile says."""

    name: str
    pid: int
    pgid: int
    command: tuple[str, ...]
    kind: str = "process"  # process, or compose (then ``project`` is set and ``pid`` is the owner's)
    project: str = ""
    owner: int = 0  # the process that started it; 0 when the record does not say


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def write_pidfile(path: Path, *, name: str, pid: int, pgid: int, command: tuple[str, ...]) -> None:
    _write(
        path,
        {
            "pid": pid,
            "pgid": pgid,
            "started_at": time.time(),
            "command_sha256": command_digest(command),
            "command": list(command),
            "name": name,
            "kind": "process",
            "owner_pid": os.getpid(),
        },
    )


def write_compose_record(path: Path, *, name: str, project: str) -> None:
    """A compose project has no process of ours to signal; the record names the project to take down."""
    command = ("docker", "compose", "-p", project)
    _write(
        path,
        {
            "pid": os.getpid(),
            "pgid": os.getpid(),
            "started_at": time.time(),
            "command_sha256": command_digest(command),
            "command": list(command),
            "name": name,
            "kind": "compose",
            "project": project,
            "owner_pid": os.getpid(),
        },
    )


def read_pidfile(path: Path) -> Record | None:
    """The record in a file, or ``None``. A record of ours with a bad digest is removed;
    any other file (not JSON, or JSON without our marker, such as a service's own data) is left alone."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "command_sha256" not in data:
        return None
    if str(data.get("name") or "") != path.stem or path.parent.name == path.stem:
        return None  # a pidfile is ``<scope>/<name>.json``; one inside a data directory is a service's own file
    try:
        pid = int(data.get("pid") or 0)
        pgid = int(data.get("pgid") or pid)
        command = tuple(str(part) for part in (data.get("command") or ()))
        kind = str(data.get("kind") or "process")
        project = str(data.get("project") or "")
        if pid <= 0 or str(data["command_sha256"]) != command_digest(command) or kind not in {"process", "compose"}:
            raise ValueError("digest")
        if kind == "compose" and not project:
            raise ValueError("project")
        owner = int(data.get("owner_pid") or 0)
    except (TypeError, ValueError):
        path.unlink(missing_ok=True)  # one of ours, but not a record to trust: never a reason to signal anything
        return None
    return Record(path.stem, pid, pgid, command, kind, project, owner)


def _read_legacy(path: Path) -> Record | None:
    try:
        parts = path.read_text(encoding="utf-8").split(maxsplit=2)
        pid = int(parts[0])
        pgid = int(parts[1]) if len(parts) > 1 else pid
        command = tuple(str(part) for part in json.loads(parts[2])) if len(parts) > 2 else ()
    except (OSError, IndexError, ValueError):
        return None
    return Record(path.stem, pid, pgid, command)


def is_ours(pid: int, command: tuple[str, ...]) -> bool:
    """A pid from an earlier process is ours only while it still runs the recorded command."""
    return bool(command) and pid_alive(pid) and same_command(command_of(pid), command)


def records_under(root: Path, legacy_roots: tuple[Path, ...] = ()) -> list[tuple[Path, Record | None]]:
    """Every pidfile under *root* (and *legacy_roots*), with its record or ``None`` when it is not one of ours."""
    records = [(p, read_pidfile(p)) for p in sorted(root.rglob("*.json")) if p.is_file()] if root.is_dir() else []
    for legacy in legacy_roots:
        records += (
            [(p, _read_legacy(p)) for p in sorted(legacy.glob("*.pid")) if p.is_file()] if legacy.is_dir() else []
        )
    return records


def owner_running(record: Record) -> bool:
    """Is the run that started it still going (and not this process)? Then it is not a leftover."""
    return record.owner not in (0, os.getpid()) and pid_alive(record.owner)


def reap_leftovers(
    root: Path,
    *,
    legacy_roots: tuple[Path, ...] = (),
    grace_s: float = 2.0,
    force: bool = False,
    names: Iterable[str] | None = None,
    down: Callable[[str, float], bool] = compose_down,
) -> list[str]:
    """Stop the leftovers of an earlier run recorded under *root* (and *legacy_roots*); their names.

    Records of dead processes, of another command at that pid, and corrupt ones of ours are removed unsignalled;
    other JSON files under *root* are not touched. A process whose command cannot be read is left alone with its
    record, and so is a compose project that docker would not take down.
    A record whose owner still runs is skipped unless ``force``; ``names`` limits the pass to those services.
    """
    wanted = set(names) if names is not None else None
    reaped: list[str] = []
    for path, record in records_under(root, legacy_roots):
        if record is None:
            if path.suffix == ".pid":
                path.unlink(missing_ok=True)  # an unreadable legacy record
            continue
        if wanted is not None and record.name not in wanted:
            continue
        if not force and owner_running(record):
            continue
        if record.kind == "compose":
            if down(record.project, grace_s):
                path.unlink(missing_ok=True)
                reaped.append(record.name)
                logger.warning("reaped leftover compose project %s", record.project)
            else:
                logger.warning("compose project %s could not be taken down; its record is kept", record.project)
            continue
        if not pid_alive(record.pid):
            path.unlink(missing_ok=True)
            continue
        current = command_of(record.pid)
        if not current:
            continue
        if not same_command(current, record.command):
            path.unlink(missing_ok=True)
            continue
        stop_group(record.pgid, grace_s)
        path.unlink(missing_ok=True)
        reaped.append(record.name)
        logger.warning("reaped leftover service %s (pid %s)", record.name, record.pid)
    return reaped
