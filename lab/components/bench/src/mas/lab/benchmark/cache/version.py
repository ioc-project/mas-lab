#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The MAS Lab build that wrote a run-cache entry.

A live run writes ``mas_lab_version`` and ``mas_lab_commit`` in the entry's ``run.json`` (the build is
``mas.ctl.run_record.mas_lab_build``): the installed package version and a hash of the source of ``mas.lab`` and
``mas.runtime``, since MAS Lab does not use git. It is a record, not a gate: an entry is reused whatever built it. Use
it after a bug is found, to tell which entries the bug can have touched (``mas-lab benchmark show``).
"""

from __future__ import annotations

import json
from pathlib import Path

from mas.ctl.run_record import UNKNOWN, package_version, source_hash


def entry_build(entry: Path) -> dict[str, str]:
    """The MAS Lab version and commit recorded in an entry's ``run.json``, ``unknown`` when not recorded."""
    try:
        run = json.loads((Path(entry) / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}
    run = run if isinstance(run, dict) else {}
    return {key: str(run.get(key) or UNKNOWN) for key in ("mas_lab_version", "mas_lab_commit")}


__all__ = ["UNKNOWN", "entry_build", "package_version", "source_hash"]
