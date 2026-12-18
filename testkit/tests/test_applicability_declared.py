#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a plugin is held to comes from what it declares, in one table per kit, never from an invariant's own guess."""

from __future__ import annotations

import ast
from pathlib import Path

from mas.testkit import catalog

CONTRACTS = Path(catalog.__file__).parent / "contracts"
BASE = "base.py"


def test_no_kit_decides_by_itself_that_an_invariant_does_not_apply() -> None:
    """A kit module never raises ``NotApplicable`` or ``NotChecked``: whether an invariant applies is the table's job
    (``catalog/applies.d``), and a check that cannot run is a failure, never a skip."""
    offenders = []
    for path in sorted(CONTRACTS.glob("*.py")):
        if path.name == BASE:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Raise) and node.exc is not None:
                target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                if isinstance(target, ast.Name) and target.id in {"NotApplicable", "NotChecked"}:
                    offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], f"kits that decide applicability or skip a check themselves: {offenders}"


def test_every_applicability_table_matches_its_kit() -> None:
    assert [p for p in catalog.problems() if "applies.d" in p or "requires" in p or "feature" in p] == []
