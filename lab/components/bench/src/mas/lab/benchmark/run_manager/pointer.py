#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Last-run pointer file helpers."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.xdg import mas_state_root


# Canonical write target (XDG state dir).
def last_run_write_path() -> Path:
    return mas_state_root() / "last-run.json"


def resolve_last_run_file() -> Path | None:
    """Return the last-run pointer file when present (XDG state dir)."""
    canonical = last_run_write_path()
    return canonical if canonical.is_file() else None


def read_last_run_dir(pointer: dict) -> Path:
    """The run folder a last-run pointer names.

    The pointer spells it as ``recorded_path`` does: relative to the workspace you are in, ``~/...`` under
    the home folder, else ``name#hash``, found under the labs and runs folders or the current folder.
    A run written with ``-o`` to a folder none of those reach cannot be named without its host path:
    this raises ``FileNotFoundError`` and the caller falls back to the newest run it can list.
    """
    from mas.lab.paths import benchmark_search_roots, resolve_recorded_path
    from mas.lab.workspace import find_workspace_root

    return resolve_recorded_path(
        pointer["run_dir"], base=find_workspace_root(), search=[*benchmark_search_roots(), Path.cwd()]
    )
