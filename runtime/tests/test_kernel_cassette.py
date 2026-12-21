#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The cassette: what a kernel does for the events it is fed, recorded and held to (the oracle of a kernel change)."""

from __future__ import annotations

import pytest
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived
from mas.testkit.machines.cassette import PARTS, Cassette, Tape, main

pytestmark = pytest.mark.no_cassette


def turn(text: str = "hi", answer: str = "ok") -> Tape:
    with Tape() as tape:
        kernel = RuntimeKernel()
        kernel.transition(UserInputReceived(user_turn_id="t1", text=text))
        kernel.transition(CtxAssemblyComplete())
        cid = kernel.run.allocated_high
        kernel.transition(EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="STOP", text=answer))
    return tape


def test_a_turn_is_one_line_per_event_with_every_part() -> None:
    lines = turn().cassette.lines
    assert [line["event"]["__type__"] for line in lines] == [
        "UserInputReceived",
        "CtxAssemblyComplete",
        "EngineIoReturn",
    ]
    assert all(set(PARTS) <= set(line) for line in lines)
    ctx = lines[1]
    assert [c[0] for c in ctx["commands"]][:1] == ["pattern.handle_event"]
    assert any(c[0] == "gov.judge_egress" and c[2] == "ALLOW" for c in ctx["commands"])
    assert lines[2]["ledger"][-1]["text"] == "ok"


def test_the_same_turn_gives_the_same_cassette_and_a_change_is_found() -> None:
    golden = turn().cassette
    assert turn().cassette.differences(golden) == []
    found = turn(answer="other").cassette.differences(golden)
    assert found
    assert any("ledger differs" in d for d in found)


def test_a_cassette_kept_as_digests_holds_the_kernel_as_strictly(tmp_path) -> None:
    full = turn().cassette
    kept = Cassette.load(full.hashed().dump())
    assert turn().cassette.differences(kept) == []
    assert any("differs" in d for d in turn(text="other").cassette.differences(kept))
    assert len(kept.dump()) < len(full.dump()) / 4


def test_the_tape_puts_the_kernel_back_as_it_found_it() -> None:
    before = RuntimeKernel.transition
    turn()
    assert RuntimeKernel.transition is before


def test_the_digests_of_a_directory_are_kept_by_the_tool(tmp_path, capsys) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "tests_test_x.py_test_one.jsonl").write_text(turn().cassette.dump(), encoding="utf-8")
    (tmp_path / "a" / "tests_test_y.py_test_two.jsonl").write_text(turn().cassette.dump(), encoding="utf-8")
    assert main([str(tmp_path / "a"), str(tmp_path / "b"), "test_x"]) == 0
    assert [p.name for p in (tmp_path / "b").iterdir()] == ["tests_test_x.json"]
    from mas.testkit.machines.cassette import find

    assert turn().cassette.differences(find(tmp_path / "b", "tests/test_x.py::test_one")) == []
    assert find(tmp_path / "b", "tests/test_x.py::test_none") is None
    assert main([]) == 2
