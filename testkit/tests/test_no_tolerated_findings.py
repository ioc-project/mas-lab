#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A registered plugin that breaks an invariant is a red test, never a tolerated one: no kit test marks an expected
failure or keeps a table of findings to excuse."""

from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOLERANCE = re.compile(r"^(KNOWN|FINDINGS|TOLERATED|NOT_HERMETIC)\w*\s*(:[^=\n]*)?=", re.MULTILINE)


def _sources() -> list[Path]:
    return [p for p in sorted(HERE.glob("*.py")) if p != Path(__file__).resolve()]


def test_no_kit_test_expects_a_failure() -> None:
    found = [p.name for p in _sources() if "xfail" in p.read_text(encoding="utf-8")]
    assert found == [], f"expected-failure marks hide findings: {found}"


def test_no_kit_test_keeps_a_table_of_tolerated_findings() -> None:
    found = [p.name for p in _sources() if TOLERANCE.search(p.read_text(encoding="utf-8"))]
    assert found == [], f"tables of findings to excuse: {found}"


def test_the_guard_sees_what_it_guards() -> None:
    assert len(_sources()) > 20
    assert TOLERANCE.search("KNOWN: dict[tuple[str, str], str] = {}\n")
    assert TOLERANCE.search("FINDINGS = {}\n")
    assert not TOLERANCE.search("known = {}\n")
