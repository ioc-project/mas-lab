#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Show the result of ``certify-all`` in the job summary of a pull request.

``summary REPORT.json`` turns the report of ``certify-all --report`` into markdown: the violated invariants, the
invariants of a plugin's contract that did not run, and the plugins the kit could not build. A plugin is compliant
when it has none of them.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _table(rows: list[dict], columns: list[tuple[str, str]]) -> list[str]:
    lines = ["| " + " | ".join(title for title, _ in columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    for r in rows:
        cells = [str(r.get(key) or "") for _, key in columns]
        lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ")[:200] for c in cells) + " |")
    return lines


def summary(report: dict) -> str:
    """Markdown for the job summary of one ``certify-all`` report."""
    lines = ["## Plugin certificates", ""]
    lines.append(
        f"{len(report.get('certified', []))} certified, {len(report.get('skipped', []))} skipped, "
        f"{len(report.get('failed', []))} violated invariants, {len(report.get('unchecked', []))} not checked, "
        f"{len(report.get('vacuous', []))} vacuous, {len(report.get('uncertifiable', []))} not certifiable."
    )
    sections = (
        (
            "failed",
            "Violated invariants (fail the run)",
            [("Kind", "kind"), ("Plugin", "plugin"), ("Invariant", "invariant"), ("Detail", "detail")],
        ),
        (
            "unchecked",
            "Invariants of the contract that did not run (fail the run)",
            [("Kind", "kind"), ("Plugin", "plugin"), ("Invariant", "invariant"), ("Why", "detail")],
        ),
        (
            "vacuous",
            "Invariants no registered plugin runs (fail the run)",
            [("Kind", "kind"), ("Invariant", "invariant"), ("Why", "detail")],
        ),
        ("uncertifiable", "Not certifiable (fail the run)", [("Kind", "kind"), ("Plugin", "plugin"), ("Why", "why")]),
    )
    for key, title, columns in sections:
        rows = report.get(key, [])
        lines += ["", f"### {title}: {len(rows)}", ""]
        lines += _table(rows, columns) if rows else ["None."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summary", help="markdown job summary of a certify-all report")
    s.add_argument("report")
    args = parser.parse_args(argv)
    sys.stdout.write(summary(json.loads(Path(args.report).read_text(encoding="utf-8"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
