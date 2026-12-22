#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The record of one run, in a folder: what was run (``run.json``), how it ended (``result.json``) and its events.

A lab run keeps the same files in its run-cache entry, so one reader opens either. ``--run-dir DIR`` on ``chat``,
``tui``, ``serve`` and ``run-mas`` writes them for a standalone run: ``DIR/run.json`` when the agents are built,
``DIR/traces/events.jsonl`` while it runs, ``DIR/result.json`` when it ends. The folder is the active run (see
``recording``), so the event log, the executor and each command find it the same way.
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

from mas.runtime.driver.obs_sinks import sink_losses_total
from mas.runtime.registry import route_state

UNKNOWN = "unknown"


#: The packages whose source makes up the build hash.
HASHED_PACKAGES = ("mas.lab", "mas.runtime")
HASH_LENGTH = 16


@functools.lru_cache(maxsize=1)
def source_hash() -> str:
    """Short content hash of the installed ``mas.lab`` and ``mas.runtime`` ``.py`` files (``unknown``: none found).

    File contents are hashed, never mtimes or sizes, with their paths relative to the package, so the hash is the same
    for the same source wherever it is installed. MAS Lab does not use git: the build is read from what is installed."""
    digest = hashlib.sha256()
    found = False
    for package in HASHED_PACKAGES:
        try:
            paths = list(importlib.import_module(package).__path__)
        except (ImportError, AttributeError):
            continue
        for root in sorted({Path(p) for p in paths}):
            for file in sorted(root.rglob("*.py")):
                try:
                    data = file.read_bytes()
                except OSError:
                    continue
                digest.update(f"{package}/{file.relative_to(root).as_posix()}\0".encode())
                digest.update(hashlib.sha256(data).digest())
                found = True
    return digest.hexdigest()[:HASH_LENGTH] if found else UNKNOWN


@functools.lru_cache(maxsize=1)
def package_version() -> str:
    """The installed MAS Lab package version, ``unknown`` when it is not installed."""
    for dist in ("mas-lab-ctl", "mas-lab-component-bench", "mas-lab"):
        try:
            return metadata.version(dist)
        except metadata.PackageNotFoundError:
            continue
    return UNKNOWN


def mas_lab_build() -> dict[str, str]:
    """``{"mas_lab_version": ..., "mas_lab_commit": ...}`` of this MAS Lab: the package version and the build hash
    (the key keeps its old name for compatibility). A record, not a gate: use it after a bug is found, to tell which
    runs it can have touched. ``run.json`` of a standalone run also carries the hash as ``source_hash``; it is
    computed once per process (about 0.2 s on first use: it reads every ``.py`` of the two packages)."""
    return {"mas_lab_version": package_version(), "mas_lab_commit": source_hash()}


def model_data_of_agents(specs: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The ``model_data`` records of agent specs, as ``{agent: {model row id: record}}``.

    ``specs`` maps an agent id to its compiled ``spec`` (the one a run builds). Rows without a record are left out."""
    found: dict[str, dict[str, Any]] = {}
    for agent, spec in specs.items():
        rows = {
            str(row.get("id") or row.get("model") or index): row["model_data"]
            for index, row in enumerate((spec or {}).get("models") or [])
            if isinstance(row, dict) and row.get("model_data")
        }
        if rows:
            found[str(agent)] = rows
    return found


def _agent_spec(instance: Any) -> Mapping[str, Any]:
    """The compiled spec an instance was built with."""
    return getattr(getattr(getattr(instance, "kernel", None), "config", None), "agent_spec", None) or {}


class RunFolder:
    """One run's folder: ``run.json``, ``result.json`` and ``traces/events.jsonl``.

    ``info`` is what the command line adds to ``run.json``: the override paths, Flavour, model and seed."""

    def __init__(self, path: str | Path, **info: Any) -> None:
        self.path = Path(path).expanduser().resolve()
        self.info = info
        self._started = datetime.now(timezone.utc)
        self._losses_before = sink_losses_total()  # the process total when the run began; ``finish`` reports the rest
        # the routing this run announces is its own (a command that keeps the run gives it its log when it opens it)
        self.routing = route_state.RoutingLog()
        route_state.bind(self.routing)

    @property
    def events_file(self) -> Path:
        return self.path / "traces" / "events.jsonl"

    def start(
        self,
        *,
        manifest: Path | str | None = None,
        overlays: Sequence[Path | str] = (),
        prompts: Sequence[str] = (),
        instances: Mapping[str, Any] | None = None,
    ) -> None:
        """Make the folder and write ``run.json``: what this run is, and what its agents decided on.

        ``instances`` maps an agent id to the instance built for it; their compiled specs give ``model_data``."""
        self.path.mkdir(parents=True, exist_ok=True)
        info = dict(self.info)
        record: dict[str, Any] = {
            "run_id": self.path.name,
            "created_at": _stamp(self._started),
            "manifest": str(Path(manifest).resolve()) if manifest else None,  # none: the agent came from flags
            "overlays": [str(o) for o in overlays],
            # the paths only: a value may be a credential
            "overrides": [str(o).split("=", 1)[0] for o in info.get("overrides") or ()],
            "prompt": list(prompts),
            "flavour": info.get("flavour"),
            "model": info.get("model"),
            "model_seed": info.get("seed"),
            **mas_lab_build(),
            "source_hash": source_hash(),  # the build hash under its own name; ``mas_lab_commit`` is its old alias
        }
        record = {key: value for key, value in record.items() if value not in (None, [], "")}
        model_data = model_data_of_agents({str(aid): _agent_spec(inst) for aid, inst in (instances or {}).items()})
        if model_data:
            record["model_data"] = model_data
        (self.path / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    def finish(self, exit_code: int) -> None:
        """Write ``result.json`` when the run ends."""
        self.path.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        result = {
            "status": "ok" if exit_code == 0 else "error",
            "exit_code": int(exit_code),
            "elapsed_ms": round((now - self._started).total_seconds() * 1000, 1),
            "executed_at": _stamp(now),
        }
        lost = _lost_since(self._losses_before)
        if lost:
            result["sink_drops"] = lost  # sinks that dropped, failed on or timed out on records: never silent
        routing = self._keep_routing()
        if routing:
            result["routing"] = routing
        (self.path / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")

    def _keep_routing(self) -> dict[str, Any]:
        """The routing the run was announced under: the last state's record, the count, and the blobs in ``routing/``.

        Additive: a run that announced none writes nothing. The folder ``routing/`` is an object store, so a replay
        opens it with :func:`routing_store`."""
        states = self.routing.states()
        if not states:
            return {}
        store = routing_store(self.path)
        for state in states:
            store.put(state.blob)
        return {**states[-1].record, "states": len(states)}


ROUTING_DIR = "routing"


def routing_store(run_dir: Path | str) -> Any:
    """The object store of a run folder's routing snapshots (a folder ``routing/``)."""
    from mas.runtime.contracts.object_store import new_object_store

    return new_object_store({"type": "filesystem", "params": {"path": str(Path(run_dir) / ROUTING_DIR)}})


def routing_of(run_dir: Path | str) -> dict[str, Any] | None:
    """The ``routing`` record of a run folder's ``result.json``, or ``None`` when the run recorded none."""
    try:
        data = json.loads((Path(run_dir) / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    record = data.get("routing") if isinstance(data, dict) else None
    return record if isinstance(record, dict) else None


def restore_routing(run_dir: Path | str, state: route_state.RouteState) -> Any:
    """Put *state* back on the routing a run folder recorded, with no provider asked: the replay path of a route.

    Raises :class:`~mas.runtime.registry.route_state.RouteStateMismatch` when the run recorded none, or when the
    snapshot or the table version cannot be reproduced."""
    record = routing_of(run_dir)
    if record is None:
        raise route_state.RouteStateMismatch(f"{run_dir} recorded no routing")
    return state.restore(record, routing_store(run_dir))


def _lost_since(before: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, int]]:
    """What the sinks lost since the reading ``before`` of ``sink_losses_total``, by sink then counter."""
    out: dict[str, dict[str, int]] = {}
    for sink, counts in sink_losses_total().items():
        grown = {k: n - before.get(sink, {}).get(k, 0) for k, n in counts.items()}
        grown = {k: n for k, n in grown.items() if n > 0}
        if grown:
            out[sink] = grown
    return out


_ACTIVE: ContextVar[RunFolder | None] = ContextVar("mas_run_folder", default=None)
_PENDING: ContextVar[_Slot | None] = ContextVar("mas_run_slot", default=None)

PLACEHOLDERS = ("name", "date", "time", "id")


def active_run() -> RunFolder | None:
    """The folder of the run in progress, set by ``--run-dir`` or ``mas_ctl.run_dir``; ``None`` for a run that keeps
    none."""
    return _ACTIVE.get()


class _Slot:
    """The run a command may keep: ``--run-dir`` names it at once, ``mas_ctl.run_dir`` once the config is read."""

    def __init__(self, *, off: bool, info: Mapping[str, Any]) -> None:
        self.off = off
        self.info = dict(info)
        self.folder: RunFolder | None = None
        self.routing = route_state.RoutingLog()
        self._token: Any = None

    def open(self, folder: RunFolder) -> None:
        self.folder = folder
        folder.routing = self.routing  # what was announced before the folder opened belongs to it
        route_state.bind(self.routing)
        self._token = _ACTIVE.set(folder)

    def close(self, code: int) -> None:
        if self.folder is None:
            return
        _ACTIVE.reset(self._token)
        self.folder.finish(code)


@contextmanager
def _keeping(slot: _Slot) -> Iterator[None]:
    """Hold ``slot`` while the block runs and write ``result.json`` of the folder it opened, if any, when it ends.

    The exit code is the one the block exits with (``SystemExit``); an exception is an error, a plain return is ok."""
    token = _PENDING.set(slot)
    log_token = route_state.bind(slot.routing)
    code = 1
    try:
        yield
        code = 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        raise
    finally:
        route_state.unbind(log_token)
        _PENDING.reset(token)
        slot.close(code)


@contextmanager
def recording(folder: RunFolder | None) -> Iterator[None]:
    """Make ``folder`` the active run, and write its ``result.json`` when the block ends."""
    if folder is None:
        yield
        return
    slot = _Slot(off=False, info=folder.info)
    slot.open(folder)
    with _keeping(slot):
        yield


@contextmanager
def keeping_run(path: str | None, *, off: bool = False, **info: Any) -> Iterator[None]:
    """The run of one command. ``path`` is ``--run-dir``; ``off`` is ``--no-run-dir``.

    With a path the folder is the active run at once. Without one, ``start_configured_run`` may open it later, from
    ``mas_ctl.run_dir``, once the command has read its config. ``info`` is what ``run.json`` adds from the flags."""
    slot = _Slot(off=off, info=info)
    if path and not off:
        slot.open(RunFolder(path, **info))
    with _keeping(slot):
        yield


def run_dir_from_pattern(pattern: str, *, name: str, base: Path, now: datetime | None = None) -> Path:
    """The folder a ``mas_ctl.run_dir`` pattern names for one run.

    ``{name}`` is the agent or MAS name, ``{date}`` ``YYYY-MM-DD``, ``{time}`` ``HHMMSS`` (UTC) and ``{id}`` eight
    random hex characters. A relative pattern is relative to ``base``. Any other ``{...}`` is an error."""
    import string
    import uuid

    when = now or datetime.now(timezone.utc)
    known = {
        "name": name,
        "date": when.strftime("%Y-%m-%d"),
        "time": when.strftime("%H%M%S"),
        "id": uuid.uuid4().hex[:8],
    }
    for _, field, _, _ in string.Formatter().parse(pattern):
        if field is not None and field not in known:
            raise ValueError(
                f"mas_ctl.run_dir {pattern!r} has the unknown placeholder {{{field}}}; "
                f"use {', '.join('{' + p + '}' for p in PLACEHOLDERS)}"
            )
    path = Path(pattern.format(**known)).expanduser()
    return path if path.is_absolute() else base / path


def start_configured_run(pattern: str | None, *, name: str, base: Path) -> RunFolder | None:
    """Open the run folder ``mas_ctl.run_dir`` asks for, unless ``--run-dir`` or ``--no-run-dir`` already decided.

    Returns the folder, or ``None`` when the run keeps none. A folder that already holds a run is an error: add
    ``{time}`` or ``{id}`` to the pattern, so a run never overwrites another."""
    slot = _PENDING.get()
    if slot is None or slot.off or slot.folder is not None or not pattern:
        return None
    path = run_dir_from_pattern(str(pattern), name=name, base=base)
    if (path / "run.json").exists():
        raise ValueError(
            f"mas_ctl.run_dir {str(pattern)!r} names {str(path)!r}, which already holds a run; "
            "add {time} or {id} to the pattern so each run has its own folder"
        )
    folder = RunFolder(path, **slot.info)
    slot.open(folder)
    return folder


def record_run_start(
    *,
    manifest: Path | str | None = None,
    overlays: Sequence[Path | str] = (),
    prompts: Sequence[str] = (),
    instances: Mapping[str, Any] | None = None,
) -> None:
    """Write ``run.json`` of the active run, once its agents are built. Nothing happens when no run is active."""
    folder = active_run()
    if folder is not None:
        folder.start(manifest=manifest, overlays=overlays, prompts=prompts, instances=instances)


def _stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")
