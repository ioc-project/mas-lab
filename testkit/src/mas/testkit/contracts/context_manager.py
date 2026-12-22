#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The context manager conformance kit.

A context manager trims or compresses the committed history before each model call: ``manage_history(past,
budget_tokens)`` returns what the model is shown of it. The provider checks the result as a typed ``messages[]`` list
before it counts a token, so a strategy must keep every tool ask next to its results and keep a user turn whole. This
kit asks it over histories with and without tool rounds and over budgets from zero to huge.

Run it from the command line, ``mas-ctl verify --plugin context_manager sliding_window``, or in pytest::

    class TestMyManager(ContextManagerConformance):
        plugin_class = MyManager

Hook (optional): ``make_plugin()`` (default ``plugin_class()``). A manager that trims to a token budget declares it with
the class attribute ``counts_tokens = True``; one that counts turns or messages leaves it ``False``.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mas.testkit.contracts.base import Kit, PluginConformance, chat_turn, make_registry

INVARIANTS, invariant = make_registry()

BUDGETS = (0, 1, 50, 2_000, 10_000_000)
TOKEN_BUDGETS = BUDGETS[1:]  # a budget of 0 means "none given": the manager has nothing to fit


@dataclass
class ContextManagerSubject:
    make: Callable[[], Any]
    name: str


def _histories() -> list[list[dict]]:
    long_text = "word " * 400
    return [
        [],
        chat_turn(1),
        [m for n in range(1, 6) for m in chat_turn(n)],
        [m for n in range(1, 7) for m in chat_turn(n, tools=n % 3)],
        [m for n in range(1, 5) for m in chat_turn(n, tools=2, text=long_text)],
    ]


def _run(plugin: Any, past: list[dict], budget: int) -> list[dict]:
    out = plugin.manage_history(copy.deepcopy(past), budget)
    return asyncio.run(out) if inspect.isawaitable(out) else out


def _grid():
    return [(h, b) for h in _histories() for b in BUDGETS]


@invariant("CM-01", "It returns a list of messages for any history and any budget, and never raises.")
def _total(s: ContextManagerSubject) -> None:
    plugin = s.make()
    for past, budget in _grid():
        got = _run(plugin, past, budget)
        assert isinstance(got, list), f"it returned {type(got).__name__}, not a list"
        assert all(isinstance(m, dict) and m.get("role") for m in got), "it returned a message with no role"


@invariant(
    "CM-02", "A tool ask stays with its results: every ask has all its results next, and no result stands alone."
)
def _tool_rounds(s: ContextManagerSubject) -> None:
    plugin = s.make()
    for past, budget in _grid():
        got = _run(plugin, past, budget)
        i = 0
        while i < len(got):
            m = got[i]
            calls = [c["id"] for c in (m.get("tool_calls") or [])] if m.get("role") == "assistant" else []
            if calls:
                after = got[i + 1 : i + 1 + len(calls)]
                answered = [r.get("tool_call_id") for r in after if r.get("role") == "tool"]
                assert sorted(answered) == sorted(calls), (
                    f"budget {budget}: an ask for {calls} is followed by results for {answered}"
                )
                i += 1 + len(calls)
                continue
            assert m.get("role") != "tool", (
                f"budget {budget}: a tool result with no ask before it ({m.get('tool_call_id')})"
            )
            i += 1


@invariant("CM-03", "A user turn is kept whole or not at all: it is never cut in the middle.")
def _turns_whole(s: ContextManagerSubject) -> None:
    plugin = s.make()
    for past, budget in _grid():
        turns: list[list[dict]] = []
        for m in past:
            if m["role"] == "user":
                turns.append([])
            turns[-1].append(m)
        got = _run(plugin, past, budget)
        for turn in turns:
            kept = [m for m in turn if m in got]
            assert len(kept) in (0, len(turn)), (
                f"budget {budget}: {len(kept)} of the {len(turn)} messages of {turn[0]['content']!r} are kept"
            )


@invariant("CM-04", "What it keeps stays in order, and it leaves the history it was given as it was.")
def _order_and_input(s: ContextManagerSubject) -> None:
    plugin = s.make()
    for past, budget in _grid():
        before = copy.deepcopy(past)
        out = plugin.manage_history(past, budget)
        got = asyncio.run(out) if inspect.isawaitable(out) else out
        assert past == before, f"budget {budget}: it changed the history it was given"
        at = [past.index(m) for m in got if m in past]
        assert at == sorted(at), f"budget {budget}: it kept the messages out of their order"


@invariant("CM-05", "It is a function of the history and the budget: the same inputs give the same output.")
def _deterministic(s: ContextManagerSubject) -> None:
    for past, budget in _grid():
        one = _run(s.make(), past, budget)
        two = _run(s.make(), past, budget)
        assert one == two, f"budget {budget}: two different answers for one history"


@invariant(
    "CM-06",
    "It never returns more messages than it was given plus one summary.",
)
def _no_growth(s: ContextManagerSubject) -> None:
    plugin = s.make()
    for past, budget in _grid():
        got = _run(plugin, past, budget)
        assert len(got) <= len(past) + 1, f"budget {budget}: {len(past)} messages became {len(got)}"


@invariant(
    "CM-07",
    "It keeps no hidden state: after other histories, a history gets what a fresh manager gives.",
)
def _no_hidden_state(s: ContextManagerSubject) -> None:
    used = s.make()
    for past, budget in _grid():
        got = _run(used, past, budget)
        assert got == _run(s.make(), past, budget), (
            f"budget {budget}: a manager that has seen other histories answers differently"
        )


def _refusal(exc: Exception) -> bool:
    """The manager says it cannot fit: the trim error the assembler also raises."""
    return type(exc).__name__ == "ContextTrimmedError"


def declared(s: ContextManagerSubject) -> set[str]:
    """The optional features the manager class declares: ``counts_tokens``, that it trims to the token budget."""
    return {"token_budget"} if getattr(s.make(), "counts_tokens", False) else set()


@invariant(
    "CM-08",
    "A manager that counts tokens returns what fits the token budget, or says it cannot (the trim error).",
)
def _fits_budget(s: ContextManagerSubject) -> None:
    from mas.runtime.contracts.content_types import estimate_prompt_tokens

    for past in _histories():
        for budget in TOKEN_BUDGETS:
            try:
                got = _run(s.make(), past, budget)
            except Exception as exc:  # noqa: BLE001
                assert _refusal(exc), f"budget {budget}: raised {type(exc).__name__}: {exc}"
                continue
            size = estimate_prompt_tokens(got)
            assert size <= budget, f"budget {budget}: {len(past)} messages became {len(got)} of about {size} tokens"


KIT = Kit(INVARIANTS, "context_manager", declared)
run_invariants = KIT.run


class ContextManagerConformance(PluginConformance):
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    kit = KIT

    subject_type = ContextManagerSubject
