#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Peak memory and CPU time of this process and of the child processes it started.

Read from the operating system with the standard ``resource`` module (POSIX): nothing to install. Where it is
missing (Windows) :func:`usage` returns an empty dict, and nothing here fails.

* ``rss_peak_mb`` is the largest resident set this process has had since it started. A peak never goes down, so a
  process that runs several runs reports the largest of them; a process that runs one run (``mas-ctl chat``,
  ``mas-ctl run``, one benchmark worker) reports that run.
* ``cpu_s`` is user plus system CPU time of this process since it started.
* ``children_rss_peak_mb`` is the largest resident set of any single child process that has ended (a tool body, a
  skill script), and ``children_cpu_s`` the CPU time of all of them. The OS counts a child only once it is waited
  for, so a child still running is not in the numbers yet.
"""

from __future__ import annotations

import sys
from typing import Any

_MB = 1024 * 1024


def _rss_bytes(ru_maxrss: int) -> int:
    """``ru_maxrss`` is in bytes on macOS and in kilobytes everywhere else."""
    return int(ru_maxrss) if sys.platform == "darwin" else int(ru_maxrss) * 1024


def usage() -> dict[str, Any]:
    """Peak memory (MB) and CPU time (s) of this process and of its ended children; ``{}`` when unavailable."""
    try:
        import resource
    except ImportError:
        return {}
    try:
        own = resource.getrusage(resource.RUSAGE_SELF)
        kids = resource.getrusage(resource.RUSAGE_CHILDREN)
    except (OSError, ValueError):
        return {}
    return {
        "rss_peak_mb": round(_rss_bytes(own.ru_maxrss) / _MB, 3),
        "cpu_s": round(own.ru_utime + own.ru_stime, 3),
        "children_rss_peak_mb": round(_rss_bytes(kids.ru_maxrss) / _MB, 3),
        "children_cpu_s": round(kids.ru_utime + kids.ru_stime, 3),
    }


def max_rss_mb(snapshot: dict[str, Any] | None = None) -> float:
    """The largest peak memory, in MB, of this process or of any one child."""
    snap = usage() if snapshot is None else snapshot
    return max(float(snap.get("rss_peak_mb") or 0.0), float(snap.get("children_rss_peak_mb") or 0.0))


def total_cpu_s(snapshot: dict[str, Any] | None = None) -> float:
    """CPU seconds used by this process and its ended children."""
    snap = usage() if snapshot is None else snapshot
    return float(snap.get("cpu_s") or 0.0) + float(snap.get("children_cpu_s") or 0.0)


def sys_stats_record(*, agent_id: str = "mas") -> dict[str, Any] | None:
    """The ``sys_stats`` record of the run's end, or ``None`` when the OS gives no numbers."""
    snap = usage()
    if not snap:
        return None
    import time

    return {"kind": "sys_stats", "agent_id": agent_id, "ts": int(time.time() * 1000), "stats": snap}
