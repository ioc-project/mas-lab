#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Certify every plugin kind in parallel and say how long each kind took.

Runs ``python -m mas.testkit.validate certify-all --kind K`` once per kind, ``--jobs`` of them at a time (2 by
default, the biggest kinds first so the tail is short), merges the reports and prints one timing line per kind. The
invariants, the certificates and the exit status are those of ``task certify-all`` run with one process per kind; this
only chooses the default width and measures. Developer tooling: it reads no setting from the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def default_jobs() -> int:
    """At most 2 kinds at once, like the gate's 2 test workers: a machine shared with other work is not loaded more."""
    return max(1, min(2, (os.cpu_count() or 2) // 2))


def run_kind(kind: str, args: argparse.Namespace, workdir: Path) -> tuple[str, float, dict | None, str]:
    report_path = workdir / f"{kind}.json"
    cmd = [sys.executable, "-m", "mas.testkit.validate", "certify-all", "--kind", kind, "--report", str(report_path)]
    if args.out:
        cmd += ["--out", args.out]
    if args.changed:
        cmd += ["--changed", args.changed]
    if args.allow_uncertifiable:
        cmd.append("--allow-uncertifiable")
    started = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    took = time.monotonic() - started
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else None
    return kind, took, report, (proc.stdout + proc.stderr).strip()


def kinds_by_size() -> list[str]:
    from mas.testkit import certify

    return sorted(certify.kinds(), key=lambda k: -len(certify.registered(k)))


def render(report: dict) -> str:
    lines = [f"{len(report['certified'])} plugins certified"]
    if report["skipped"]:
        lines.append(f"{len(report['skipped'])} plugins skipped: no changed file can affect them")
    for key, label in (("failed", "FAILED"), ("unchecked", "NOT CHECKED"), ("uncertifiable", "not certifiable")):
        for r in report[key]:
            what = r.get("invariant") or r.get("why") or ""
            lines.append(f"  {label} {r['kind']} {r['plugin']} {what} {r.get('detail', '')[:100]}".rstrip())
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="write the certificates to this folder")
    parser.add_argument("--changed", metavar="FILE", help="certify only the plugins these changed files can affect")
    parser.add_argument("--jobs", type=int, default=default_jobs(), metavar="N", help="kinds at once (default: 2)")
    parser.add_argument("--allow-uncertifiable", action="store_true")
    parser.add_argument("--report", metavar="FILE", help="also write the merged report as JSON")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.changed == "-":
        parser.error("--changed - (stdin) is not supported here; give a file")
    kinds = kinds_by_size()
    merged: dict[str, list] = {k: [] for k in ("certified", "failed", "unchecked", "uncertifiable", "skipped")}
    timings: list[tuple[str, float, int]] = []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="certify-all-") as tmp, ThreadPoolExecutor(args.jobs) as pool:
        for kind, took, report, output in pool.map(lambda k: run_kind(k, args, Path(tmp)), kinds):
            if report is None:
                merged["uncertifiable"].append(
                    {"kind": kind, "plugin": "*", "why": f"the kind's process wrote no report: {output[-300:]}"}
                )
                timings.append((kind, took, 0))
                continue
            for key in merged:
                merged[key].extend(report[key])
            timings.append((kind, took, len(report["certified"]) + len(report["skipped"])))
    total = time.monotonic() - started
    if args.report:
        Path(args.report).write_text(json.dumps(merged, indent=2), encoding="utf-8")
    print(render(merged))
    for kind, took, plugins in sorted(timings, key=lambda t: -t[1]):
        print(f"  kind {kind}: {took:.1f}s ({plugins} plugins)")
    print(f"  certify-all: {total:.1f}s wall, {sum(t[1] for t in timings):.1f}s of kind time, {args.jobs} at once")
    nothing = not merged["certified"] and not args.changed
    if nothing:
        print("error: no plugin was certified", file=sys.stderr)
    broken = merged["failed"] or merged["unchecked"]
    return 1 if nothing or broken or (merged["uncertifiable"] and not args.allow_uncertifiable) else 0


if __name__ == "__main__":
    raise SystemExit(main())
