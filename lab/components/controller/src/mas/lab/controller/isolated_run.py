#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Child-process entry for one controller worker (benchmark, experiment, pipeline) with ``isolation: process``.

The job runs in its own process: its own ``sys.stdout`` / ``sys.stderr``, logging handlers, module state and
working directory, and a cancel ends the whole process group. The default, ``isolation: thread``, runs the same
:func:`mas.lab.controller.jobs.run_worker_job` in a controller thread.

Usage: ``python -m mas.lab.controller.isolated_run KIND [--result PATH]``. The payload
``{"spec": ..., "host_env": ..., "secrets": ...}`` is read from stdin, so secrets never appear in argv. The job's
settings are in ``spec["settings"]``; ``host_env`` is only the daemon's allowlist for the child. The job's
return value is written as JSON to ``--result``. The child never talks to the controller; the parent streams its
stdout / stderr into the worker record.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from pathlib import Path

from mas.lab.controller.jobs import run_worker_job


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mas.lab.controller.isolated_run")
    parser.add_argument("kind", choices=["benchmark", "experiment", "pipeline"])
    parser.add_argument("--result", type=Path, default=None)
    args = parser.parse_args(argv)

    # Same shape as the daemon's capture: plain messages on stderr.
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr, force=True)
    # Cancel sends SIGTERM to the process group: exit through the finally blocks.
    signal.signal(signal.SIGTERM, lambda _sig, _frame: sys.exit(143))

    payload = json.loads(sys.stdin.read() or "{}")
    spec = payload.get("spec")
    if not isinstance(spec, dict):
        print("isolated_run: the payload needs a `spec` object", file=sys.stderr)
        return 2
    from mas.lab.benchmark.schedule.run_batch.workers import prepare_worker_host

    prepare_worker_host(payload.get("host_env"), payload.get("secrets"))
    try:
        result = run_worker_job(args.kind, spec)  # prints its own failure
    except Exception:
        return 1
    if args.result is not None:
        try:
            args.result.write_text(json.dumps(result, default=str), encoding="utf-8")
        except (OSError, TypeError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
