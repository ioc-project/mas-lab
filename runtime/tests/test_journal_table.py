#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The durable journal as a table that vetoes the scheduler: an intent line before a call leaves,
a result line before it counts.

The kernel has no journal code. The table vetoes ``dp_scheduler.call`` and ``dp_scheduler.result``, asks the effect
``journal.append`` and takes its answer as its next input; a line that cannot be written blocks the call, and every call
after it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.machines import effects, spec
from mas.runtime.machines.journal import FileJournal
from mas.runtime.machines.policy import PolicySet
from test_policy_scripted_model import ScriptedModel

TABLE = Path(__file__).resolve().parents[1] / "src" / "mas" / "runtime" / "machines" / "journal.machine.yaml"


class Spy(ScriptedModel):
    """A scripted model whose tool call looks at the journal at the moment the tool runs."""

    def __init__(self, calls: list[tuple[str, dict]], journal: Any) -> None:
        super().__init__(calls)
        self.journal = journal
        self.seen_when_run: list[list[str]] = []

    async def ainvoke(self, io):
        if io.op != "LLM_CALL":
            self.seen_when_run.append([f"{x['kind']}:{x['tool']}" for x in self.journal.lines()])
        return await super().ainvoke(io)


class Broken:
    """A store that cannot take a line."""

    def __init__(self, fail_after: int = 0) -> None:
        self.taken: list[dict] = []
        self.fail_after = fail_after

    def append(self, line: dict) -> bool:
        if len(self.taken) >= self.fail_after:
            return False
        self.taken.append(line)
        return True


def agent(store: Any, calls: list[tuple[str, dict]]) -> tuple[RuntimeInstance, ScriptedModel]:
    model = Spy(calls, store) if isinstance(store, FileJournal) else ScriptedModel(calls)
    inst = RuntimeInstance.from_parts(engine=model)
    inst.kernel.add_policy(spec.load_file(TABLE), journal=store)
    return inst, model


def test_the_table_is_a_valid_machine_with_its_effect_registered() -> None:
    table = spec.load_file(TABLE)
    assert effects.problems(table) == []
    assert spec.check_properties(table) == []


def test_the_intent_line_is_on_disk_before_the_tool_runs_and_the_result_line_before_the_model_sees_it(
    tmp_path: Path,
) -> None:
    store = FileJournal(tmp_path / "journal.jsonl")
    inst, model = agent(store, [("lookup", {"id": 7})])
    inst.run_user_text("look up 7")
    assert model.ran == [("lookup", "ran")]
    assert model.seen_when_run == [["intent:lookup"]]  # the intent was written before the tool ran
    kinds = [(x["seq"], x["kind"], x["tool"], x["args"]) for x in store.lines()]
    assert kinds == [(0, "intent", "lookup", {"id": 7}), (1, "result", "lookup", {"id": 7})]
    assert store.lines()[1]["ok"] is True


def test_a_journal_that_cannot_take_the_intent_line_stops_the_call() -> None:
    inst, model = agent(Broken(), [("lookup", {"id": 7})])
    inst.run_user_text("look up 7")
    assert model.ran == []  # no journal, no call
    assert inst.kernel.policies.encode() == {"journal": {"store": "broken"}}


def test_once_it_is_broken_every_later_call_is_stopped_too() -> None:
    store = Broken(fail_after=1)  # the first intent is taken; the first result line is not
    inst, model = agent(store, [("a", {}), ("b", {})])
    inst.run_user_text("a then b")
    assert [tool for tool, _ in model.ran] == ["a"]  # a ran; its result line was lost; b never left
    assert inst.kernel.policies.encode() == {"journal": {"store": "broken"}}
    assert [line["kind"] for line in store.taken] == ["intent"]


def test_a_store_that_raises_is_a_store_that_failed() -> None:
    class Raises:
        def append(self, line: dict) -> bool:
            raise RuntimeError("disk gone")

    inst, model = agent(Raises(), [("lookup", {})])
    inst.run_user_text("go")
    assert model.ran == []


def test_a_journal_table_with_no_store_blocks_rather_than_pretends() -> None:
    inst = RuntimeInstance.from_parts(engine=ScriptedModel([("lookup", {})]))
    inst.kernel.add_policy(spec.load_file(TABLE))  # no store given
    inst.run_user_text("go")
    assert inst.kernel.policies.encode() == {"journal": {"store": "broken"}}


def test_the_journal_state_is_part_of_the_policy_state_a_checkpoint_carries() -> None:
    inst, _model = agent(Broken(), [("lookup", {})])
    inst.run_user_text("go")
    other = PolicySet([spec.load_file(TABLE)], services={"journal": Broken()})
    other.decode(inst.kernel.policies.encode())
    assert other.encode() == {"journal": {"store": "broken"}}


def test_an_effect_nobody_registered_is_refused_when_the_table_is_added() -> None:
    text = TABLE.read_text().replace("journal.append", "journal.nonexistent")
    with pytest.raises(ValueError, match="not registered"):
        PolicySet([spec.loads(text)])


class Routed(ScriptedModel):
    """A model whose tool results carry the route stamp the tool router adds."""

    async def ainvoke(self, io):
        ret = await super().ainvoke(io)
        if io.op == "LLM_CALL":
            return ret
        stamp = {"layer": "route", "route": "search", "version": "v1"}
        return ret.model_copy(update={"cache_events": [stamp]})


def test_the_result_line_says_which_route_ran_the_call_and_the_table_version(tmp_path: Path) -> None:
    store = FileJournal(tmp_path / "journal.jsonl")
    inst = RuntimeInstance.from_parts(engine=Routed([("lookup", {"id": 7})]))
    inst.kernel.add_policy(spec.load_file(TABLE), journal=store)
    inst.run_user_text("look up 7")
    intent, result = store.lines()
    assert "route" not in intent
    assert (result["route"], result["route_table"]) == ("search", "v1")


def test_a_result_with_no_route_stamp_has_no_route_in_its_line(tmp_path: Path) -> None:
    store = FileJournal(tmp_path / "journal.jsonl")
    inst, _model = agent(store, [("lookup", {"id": 7})])
    inst.run_user_text("look up 7")
    assert "route" not in store.lines()[1]
