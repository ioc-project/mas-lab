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
import json
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

UNKNOWN = "unknown"


def _git(*args: str) -> str | None:
    try:
        from mas.runtime.secrets import child_env

        done = subprocess.run(
            ["git", *args],
            cwd=Path(__file__).parent,
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError, RuntimeError):  # RuntimeError: no host environment installed
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


@functools.lru_cache(maxsize=1)
def mas_lab_build() -> dict[str, str]:
    """``{"mas_lab_version": ..., "mas_lab_commit": ...}`` of this MAS Lab; ``unknown`` when not found.

    The version is fine grained, as ``git describe`` gives it: the last release, the commits since it and the
    commit (``0.2.0-37-ge5fdf686``, ``-dirty`` when the tree had local changes); outside a git checkout it is the
    package version. A record, not a gate: use it after a bug is found, to tell which runs it can have touched."""
    commit = _git("rev-parse", "HEAD")
    version = _git("describe", "--tags", "--long", "--dirty", "--match", "v[0-9]*") if commit else None
    if version:
        version = version.removeprefix("v")
    else:
        try:
            version = metadata.version("mas-lab-ctl")
        except metadata.PackageNotFoundError:
            version = UNKNOWN
    return {"mas_lab_version": version, "mas_lab_commit": commit or UNKNOWN}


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
        (self.path / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


_ACTIVE: ContextVar[RunFolder | None] = ContextVar("mas_run_folder", default=None)


def active_run() -> RunFolder | None:
    """The folder of the run in progress, set by ``--run-dir``; ``None`` for a run that keeps none."""
    return _ACTIVE.get()


@contextmanager
def recording(folder: RunFolder | None) -> Iterator[None]:
    """Make ``folder`` the active run, and write its ``result.json`` when the block ends.

    The exit code is the one the block exits with (``SystemExit``); an exception is an error, a plain return is ok."""
    if folder is None:
        yield
        return
    token = _ACTIVE.set(folder)
    code = 1
    try:
        yield
        code = 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        raise
    finally:
        _ACTIVE.reset(token)
        folder.finish(code)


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
