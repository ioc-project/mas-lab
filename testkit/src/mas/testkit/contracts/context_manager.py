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

Hooks (all optional): ``make_plugin()`` (default ``plugin_class()``) and ``counts_tokens`` (``True`` for a manager that
trims to a token budget, ``False`` for one that counts turns or messages; left unset, the kit tells by whether the
budget changes what the manager returns).
"""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

BUDGETS = (0, 1, 50, 2_000, 10_000_000)
TOKEN_BUDGETS = BUDGETS[1:]  # a budget of 0 means "none given": the manager has nothing to fit


@dataclass
class ContextManagerSubject:
    make: Callable[[], Any]
    name: str
    counts_tokens: bool | None = None  # None: the kit tells from what a smaller budget changes


def _turn(n: int, *, tools: int = 0, text: str = "x") -> list[dict]:
    """One user turn: the question, then an assistant answer, with ``tools`` calls asked and answered in between."""
    out: list[dict] = [{"role": "user", "content": f"question {n} {text}"}]
    if tools:
        ids = [f"call-{n}-{i}" for i in range(tools)]
        out.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": i, "type": "function", "function": {"name": "t", "arguments": "{}"}} for i in ids
                ],
            }
        )
        out += [{"role": "tool", "tool_call_id": i, "content": f"result {i} {text}"} for i in ids]
    out.append({"role": "assistant", "content": f"answer {n} {text}"})
    return out


def _histories() -> list[list[dict]]:
    long_text = "word " * 400
    return [
        [],
        _turn(1),
        [m for n in range(1, 6) for m in _turn(n)],
        [m for n in range(1, 7) for m in _turn(n, tools=n % 3)],
        [m for n in range(1, 5) for m in _turn(n, tools=2, text=long_text)],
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
    "It is a Mealy machine with no hidden state: after other histories, a history gets what a fresh manager gives.",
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


def _counts_tokens(s: ContextManagerSubject) -> bool:
    if s.counts_tokens is not None:
        return s.counts_tokens
    plugin = s.make()
    for past in _histories():
        try:
            if _run(plugin, past, TOKEN_BUDGETS[0]) != _run(plugin, past, TOKEN_BUDGETS[-1]):
                return True
        except Exception:  # noqa: BLE001  (CM-01 reports a manager that raises)
            return True
    return False


@invariant(
    "CM-08",
    "A manager that counts tokens returns what fits the token budget, or says it cannot (the trim error).",
)
def _fits_budget(s: ContextManagerSubject) -> None:
    from mas.runtime.engine.llm_output_limits import estimate_prompt_tokens

    if not _counts_tokens(s):
        raise NotChecked("it counts turns or messages: its output does not depend on the token budget")
    for past in _histories():
        for budget in TOKEN_BUDGETS:
            try:
                got = _run(s.make(), past, budget)
            except Exception as exc:  # noqa: BLE001
                assert _refusal(exc), f"budget {budget}: raised {type(exc).__name__}: {exc}"
                continue
            size = estimate_prompt_tokens(got)
            assert size <= budget, f"budget {budget}: {len(past)} messages became {len(got)} of about {size} tokens"


def run_invariants(subject: ContextManagerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class ContextManagerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    counts_tokens: bool | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> ContextManagerSubject:
        return ContextManagerSubject(
            self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__, self.counts_tokens
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
