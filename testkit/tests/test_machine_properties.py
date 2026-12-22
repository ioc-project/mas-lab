#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The properties read off a whole table hold for every table, and a table that breaks one is found."""

from __future__ import annotations

from dataclasses import replace

import pytest
from mas.runtime.machines.spec import check_properties
from mas.testkit import machines
from mas.testkit.machines.model import Rule


@pytest.mark.parametrize("name", machines.NAMES)
def test_every_table_keeps_its_global_properties(name: str) -> None:
    assert check_properties(machines.get(name)) == []


def _mutate(name: str, change) -> list[str]:
    table = machines.get(name)
    rules = tuple(change(r) for r in table.rules)
    return check_properties(replace(table, rules=rules))


def test_an_end_of_turn_that_leaves_a_message_behind_is_found() -> None:
    def change(r: Rule) -> Rule:
        if r.input == "end" and r.set.get("queued") == "0":
            return replace(r, set={**r.set, "queued": "queued - 1"})
        return r

    assert any("whole_queue" in p or "dropped" in p for p in _mutate("host_flow", change))


def test_a_message_that_is_neither_a_turn_nor_queued_is_found() -> None:
    def change(r: Rule) -> Rule:
        if r.input == "msg" and "queued" in str(r.set) and "slot" not in r.set:
            return replace(r, set={})
        return r

    assert any("begins_a_turn_or_waits" in p for p in _mutate("host_flow", change))


def test_a_paused_batch_that_answers_is_found() -> None:
    def change(r: Rule) -> Rule:
        if r.input == "allow" and "paused" in r.guard:
            return replace(r, out="'answer'")
        return r

    assert any("a_paused_machine_sends_nothing" in p and "'answer'" in p for p in _mutate("dp_batch", change))


def test_a_call_that_survives_the_end_of_the_turn_is_found() -> None:
    def change(r: Rule) -> Rule:
        if r.input == "abort" and r.set:
            return replace(r, set={**r.set, "c": "'done'"})  # the call is not gone: it is over, but not answered
        return r

    assert check_properties(
        replace(machines.get("dp_batch"), rules=tuple(change(r) for r in machines.get("dp_batch").rules))
    )


def test_a_retried_call_that_is_dropped_or_sent_twice_is_found() -> None:
    table = machines.get("dp_batch_retry")
    for wrong in (2, 4):
        bad = replace(
            table,
            vars=tuple(replace(v, domain=(0, 3, wrong), init=wrong) if v.name == "sent" else v for v in table.vars),
        )
        assert any("sent_once" in p for p in check_properties(bad))
