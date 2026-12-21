#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Fold the changelog fragments of ``changelog.d/`` into ``CHANGELOG.md`` and delete them.

A lane writes one file, ``changelog.d/<lane>-<slug>.md``, holding one entry in the style of CHANGELOG.md (one bullet,
``- ...``, on one line). No lane edits CHANGELOG.md, so two lanes never conflict on it. This script puts the entries
at the top of the ``## Unreleased`` section, in file-name order (name the lanes so that order is the merge order), and
removes the fragments. Run it when the notes are cut or at the last merge, not in a lane.

``--check`` fails on a fragment that is not exactly one bullet line. ``--dry-run`` prints the result.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HEADING = "## Unreleased"


def fragments(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("*.md") if p.name.lower() != "readme.md")


def entry(path: Path) -> str:
    """The one bullet line of a fragment; ``ValueError`` when it is anything else."""
    text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)  # the licence header
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1 or not lines[0].startswith("- "):
        raise ValueError(f"{path.name}: a fragment is exactly one line starting with '- ' (after the licence header)")
    return lines[0].rstrip()


def merge(changelog: str, entries: list[str]) -> str:
    """``changelog`` with ``entries`` at the top of its Unreleased section."""
    lines = changelog.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip() == HEADING:
            return "".join([*lines[: i + 1], *(f"{e}\n" for e in entries), *lines[i + 1 :]])
    raise ValueError(f"CHANGELOG.md has no '{HEADING}' heading")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--check", action="store_true", help="only validate the fragments")
    parser.add_argument("--dry-run", action="store_true", help="print the new CHANGELOG.md, change nothing")
    args = parser.parse_args(argv)
    found = fragments(args.root / "changelog.d")
    try:
        entries = [entry(p) for p in found]
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.check or not entries:
        print(f"{len(entries)} fragments")
        return 0
    target = args.root / "CHANGELOG.md"
    try:
        merged = merge(target.read_text(encoding="utf-8"), entries)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        sys.stdout.write(merged)
        return 0
    target.write_text(merged, encoding="utf-8")
    for p in found:
        p.unlink()
    print(f"{len(entries)} fragments folded into CHANGELOG.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
