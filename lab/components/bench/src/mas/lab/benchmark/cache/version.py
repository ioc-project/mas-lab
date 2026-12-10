#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The MAS Lab build that wrote a run-cache entry.

A live run writes ``mas_lab_version`` and ``mas_lab_commit`` in the entry's ``run.json``. The version
is fine grained, as ``git describe`` gives it: the last release, the commits since it and the commit
(``0.2.0-37-ge5fdf686``, ``-dirty`` when the tree had local changes); outside a git checkout it is the
package version. It is a record, not a gate: an entry is reused whatever built it. Use it after a bug
is found, to tell which entries the bug can have touched (``mas-lab benchmark show``).
"""

from __future__ import annotations

import functools
import json
import subprocess
from importlib import metadata
from pathlib import Path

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
    """``{"mas_lab_version": ..., "mas_lab_commit": ...}`` of this MAS Lab; ``unknown`` when not found."""
    commit = _git("rev-parse", "HEAD")
    version = _git("describe", "--tags", "--long", "--dirty", "--match", "v[0-9]*") if commit else None
    if version:
        version = version.removeprefix("v")
    else:
        try:
            version = metadata.version("mas-lab-component-bench")
        except metadata.PackageNotFoundError:
            version = UNKNOWN
    return {"mas_lab_version": version, "mas_lab_commit": commit or UNKNOWN}


def entry_build(entry: Path) -> dict[str, str]:
    """The MAS Lab version and commit recorded in an entry's ``run.json``, ``unknown`` when not recorded."""
    try:
        run = json.loads((Path(entry) / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}
    run = run if isinstance(run, dict) else {}
    return {key: str(run.get(key) or UNKNOWN) for key in ("mas_lab_version", "mas_lab_commit")}
