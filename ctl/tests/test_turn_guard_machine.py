#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The turn guard mirrors its lock in the ``turn_guard`` table: each way the lock changes hands is a step the table
accepts, and a table that says otherwise (a mutant of one of its rules) is a guard that notices."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import pytest
from mas.ctl.session import turn_guard
from mas.ctl.session.turn_guard import TurnGuard
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.machines import spec


def _holder(guard: TurnGuard) -> str:
    return guard._state[0]


class _Heard(TurnGuard):
    """A guard that keeps the words its table says, in order."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.heard: list[str] = []

    def _step(self, event: str) -> str:
        said = super()._step(event)
        self.heard.append(f"{event}:{said}")
        return said


HEARD = [
    "ask:free",
    "granted:granted",  # a turn takes a free guard
    "ask_own:reenter",  # the chain re-enters it
    "ask:wait",
    "expire:refused",  # a waiter in another thread runs out of time
    "leave:left",
    "ask:free",
    "granted:granted",
    "leave:left",  # an async turn
    "ask:free",
    "granted:granted",
    "leave:left",
]


def _scenario() -> None:
    """A turn, a re-entrant turn, a waiter that is refused, and turns that follow."""
    guard = _Heard("b", wait_s=0.05)
    with guard.hold():
        assert _holder(guard) == "held"
        with guard.hold():  # the chain re-enters
            assert _holder(guard) == "held"
        other: list[BaseException] = []

        def waiter() -> None:
            try:
                with guard.hold():
                    pass
            except AgentCommError as exc:
                other.append(exc)

        t = threading.Thread(target=waiter)
        t.start()
        t.join()
        assert len(other) == 1 and _holder(guard) == "held"
    assert _holder(guard) == "free"

    async def turns() -> None:
        async with guard.ahold():
            assert _holder(guard) == "held"
        async with guard.ahold():
            pass

    asyncio.run(turns())
    assert _holder(guard) == "free"
    assert guard.heard == HEARD


def test_the_guard_steps_its_table_where_the_lock_changes_hands() -> None:
    _scenario()


def _mutants():
    """Every rule of turn_guard, changed three ways: its output, its update, its guard."""
    for i, r in enumerate(spec.load("turn_guard").rules):
        yield f"rule {i} ({r.input}) says another output", i, replace(r, out="'zzz'")
        if r.set:
            yield f"rule {i} ({r.input}) forgets its update", i, replace(r, set={})
        if r.guard != "True":
            yield f"rule {i} ({r.input}) never applies", i, replace(r, guard="False")


@pytest.mark.filterwarnings(
    "ignore::pytest.PytestUnhandledThreadExceptionWarning"
)  # the waiter thread meets the mutant
@pytest.mark.parametrize("label,index,rule", list(_mutants()), ids=lambda x: x if isinstance(x, str) else "")
def test_every_rule_of_the_turn_guard_table_has_a_mutant_the_guard_notices(
    monkeypatch: pytest.MonkeyPatch, label: str, index: int, rule: object
) -> None:
    table = spec.load("turn_guard")
    mutant = replace(table, rules=tuple(rule if j == index else r for j, r in enumerate(table.rules)))
    monkeypatch.setattr(turn_guard, "_TABLE", mutant)
    if (
        rule.accepted is False
    ):  # a stray step is refused whatever it says; the scenario takes none, so none can go wrong
        pytest.skip("a refusal rule: it applies only to a guard that lost track of its lock")
    with pytest.raises((AssertionError, RuntimeError, spec.Refusal, TimeoutError)):
        _scenario()
