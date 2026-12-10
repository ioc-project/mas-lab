#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The context manager kit is mutation-tested: each deliberately broken manager must turn its named invariant red,
and every registered manager must pass."""

from __future__ import annotations

import pytest
from mas.library.standard.plugins.context.conversation import StackConversation
from mas.runtime.engine.llm_output_limits import estimate_prompt_tokens
from mas.runtime.registry import get_registry
from mas.testkit.contracts.context_manager import (
    INVARIANTS,
    ContextManagerConformance,
    ContextManagerSubject,
    run_invariants,
)


def _turns(past: list[dict]) -> list[list[dict]]:
    turns: list[list[dict]] = []
    for m in past:
        if m["role"] == "user":
            turns.append([])
        turns[-1].append(m)
    return turns


class LastTwoTurns:
    """A correct manager: the last two user turns, whole."""

    def manage_history(self, past, budget_tokens):
        return [m for turn in _turns(past)[-2:] for m in turn]


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(ContextManagerSubject(cls, "m", getattr(cls, "counts_tokens", None)), [inv_id])
    return row[2]


class FitsTokens:
    """A correct manager that counts tokens: it drops the oldest turns until what is left fits the budget."""

    counts_tokens = True

    def manage_history(self, past, budget_tokens):
        turns = _turns(past)
        if budget_tokens <= 0:
            return list(past)
        while turns and estimate_prompt_tokens([m for turn in turns for m in turn]) > budget_tokens:
            turns.pop(0)
        return [m for turn in turns for m in turn]


class IgnoresBudget(LastTwoTurns):
    """Claims to trim to a token budget, and keeps two turns whatever it is."""

    counts_tokens = True


class RaisesOnEmpty(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        if not past:
            raise IndexError("empty")
        return super().manage_history(past, budget_tokens)


class ReturnsTuple(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        return tuple(super().manage_history(past, budget_tokens))


class DropsResults(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        return [m for m in super().manage_history(past, budget_tokens) if m["role"] != "tool"]


class KeepsLastMessages(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        return list(past[-3:])


class Reverses(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        return [m for turn in reversed(_turns(past)[-2:]) for m in turn]


class EatsItsInput(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        out = super().manage_history(past, budget_tokens)
        del past[:1]
        return out


class Moody(LastTwoTurns):
    n = 0

    def manage_history(self, past, budget_tokens):
        Moody.n += 1
        return super().manage_history(past, budget_tokens)[: None if Moody.n % 2 else 2]


class Doubles(LastTwoTurns):
    def manage_history(self, past, budget_tokens):
        return [*past, *past]


class Forgets(LastTwoTurns):
    def __init__(self) -> None:
        self.calls = 0

    def manage_history(self, past, budget_tokens):
        self.calls += 1
        return super().manage_history(past, budget_tokens)[: None if self.calls < 3 else 1]


MUTANTS = [
    (Forgets, "CM-07"),
    (RaisesOnEmpty, "CM-01"),
    (ReturnsTuple, "CM-01"),
    (DropsResults, "CM-02"),
    (KeepsLastMessages, "CM-03"),
    (Reverses, "CM-04"),
    (EatsItsInput, "CM-04"),
    (Moody, "CM-05"),
    (Doubles, "CM-06"),
    (IgnoresBudget, "CM-08"),
]


def test_last_two_turns_is_correct() -> None:
    # it counts turns, not tokens: the budget check is not applicable, and says why
    assert {i: verdict(LastTwoTurns, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), "CM-08": "skip"}


def test_a_manager_that_counts_tokens_is_correct_when_it_fits() -> None:
    assert {i: verdict(FitsTokens, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_the_kit_tells_a_token_counter_from_a_turn_counter() -> None:
    class Unflagged(FitsTokens):
        counts_tokens = None

    assert verdict(Unflagged, "CM-08") == "ok"  # a smaller budget changes its output: it is checked
    (row,) = run_invariants(ContextManagerSubject(LastTwoTurns, "m"), ["CM-08"])
    assert row[2] == "skip" and "turns or messages" in row[3]


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestLastTwoTurnsConformance(ContextManagerConformance):
    plugin_class = LastTwoTurns


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "context_manager")


@pytest.mark.parametrize("name", _registered())
def test_registered_context_manager_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("context_manager", name).load_class()
    rows = run_invariants(ContextManagerSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []


@pytest.mark.xfail(strict=True, reason="a stack capped at max_messages cuts a user turn in two, as its docs say")
def test_a_capped_stack_keeps_user_turns_whole() -> None:
    (row,) = run_invariants(ContextManagerSubject(lambda: StackConversation(max_messages=3), "stack"), ["CM-03"])
    assert row[2] == "ok", row[3]


@pytest.mark.xfail(
    strict=True,
    reason="the summarizing manager keeps the recent turns whatever the budget and does not say it cannot fit",
)
def test_the_summarizing_manager_returns_what_fits_its_token_budget() -> None:
    from mas.library.standard.plugins.context.conversation import SummarizingConversation

    subject = ContextManagerSubject(lambda: SummarizingConversation(keep_turns=1), "summarising", True)
    (row,) = run_invariants(subject, ["CM-08"])
    assert row[2] == "ok", row[3]
