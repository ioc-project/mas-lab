#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A table and the written spec agree: each says what the other checks (``mas.testkit.machines.spec``)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from mas.testkit import machines
from mas.testkit.machines import spec

pytestmark = pytest.mark.skipif(spec.docs_dir() is None, reason="the documents are not next to the kit")

TABLES = [machines.get(n) for n in machines.NAMES]


def test_the_tables_and_the_documents_agree() -> None:
    assert spec.problems(TABLES) == []


def test_a_row_the_document_lost_is_reported() -> None:
    dp = machines.get("dp_scheduler")
    bad = replace(
        dp, inputs=tuple(replace(i, spec=("kernel-invariants#99",)) if i.name == "pause" else i for i in dp.inputs)
    )
    assert any(
        "kernel-invariants#99" in p
        for p in spec.problems([bad, machines.get("activation"), machines.get("timer_inbox")])
    )


def test_a_rule_that_cites_nothing_is_reported() -> None:
    act = machines.get("activation")
    bad = replace(act, inputs=tuple(replace(i, spec=()) if i.name == "start" else i for i in act.inputs))
    assert any(
        "start" in p and "cites no row" in p
        for p in spec.problems([bad, machines.get("dp_scheduler"), machines.get("timer_inbox")])
    )


def test_a_documented_row_no_table_checks_is_reported() -> None:
    # without the activation table, its documented events are cited by nobody
    out = spec.problems([machines.get("dp_scheduler"), machines.get("timer_inbox")])
    assert any(p.startswith("activation-state#start") for p in out)


def test_a_reason_for_a_row_a_table_cites_is_reported() -> None:
    dp = machines.get("dp_scheduler")
    cited = next(iter(spec.cited([dp])))
    try:
        spec.NOT_A_MACHINE_ROW[cited] = "x"
        assert any("drop it from the list" in p for p in spec.problems(TABLES))
    finally:
        del spec.NOT_A_MACHINE_ROW[cited]


def test_every_reason_names_a_row_the_documents_have() -> None:
    assert set(spec.NOT_A_MACHINE_ROW) <= set(spec.rows())


def test_the_tables_of_the_documents_are_written_from_the_specs() -> None:
    from mas.testkit.machines import docs

    assert docs.problems() == []


def test_a_table_edited_by_hand_in_a_document_is_found(tmp_path) -> None:
    from mas.testkit.machines import docs

    for name in docs.FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((spec.docs_dir() / name).read_text(encoding="utf-8").replace("`turns + 1`", "`turns + 2`"))
    assert any("differs from its spec" in p for p in docs.problems(tmp_path))
