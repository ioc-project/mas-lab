#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The summarizer kit is mutation-tested: each broken summarizer turns its named invariant red; registered pass."""

from __future__ import annotations

import json
import random

import pytest
from kit_rows import OUTSIDE, one_row
from mas.runtime.boundary.model_doors import summarizer_api
from mas.testkit.contracts.summarizer import INVARIANTS, SummarizerConformance, SummarizerSubject, run_invariants


class _Door:
    """The ``model.call`` the host built, shaped as the engine call the mutants below read."""

    def __init__(self, api) -> None:
        self.asummarize_messages = api.model.call


class Good:
    """Reads the messages as text, asks the engine, and answers its text or nothing."""

    USES = frozenset({"model.call"})

    def __init__(self) -> None:
        self._engine = None

    def bind_engine(self, engine, **_):
        # what the host gives it: only the summary call, never the engine
        api = summarizer_api(type(self), engine)
        self._engine = _Door(api) if api is not None else None

    @staticmethod
    def _view(messages):
        lines = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, list):
                c = "\n".join(p.get("text", "") if p.get("type") == "text" else f"[{p.get('type')}]" for p in c)
            calls = " ".join(
                f"call {t['function']['name']}({t['function']['arguments']})" for t in m.get("tool_calls") or []
            )
            lines.append(f"{m.get('role')}: {c or ''}{calls}")
        return "\n".join(lines)

    async def summarize(self, messages):
        fn = getattr(self._engine, "asummarize_messages", None)
        if fn is None:
            return None
        text = await fn(
            [
                {"role": "system", "content": "Summarize, keeping the key facts, decisions and identifiers."},
                {"role": "user", "content": self._view(messages)},
            ]
        )
        return text.strip() or None if isinstance(text, str) else None


class BareInstruction(Good):
    async def summarize(self, messages):
        fn = getattr(self._engine, "asummarize_messages", None)
        text = await fn([{"role": "system", "content": "summarize"}, {"role": "user", "content": self._view(messages)}])
        return text.strip() or None if isinstance(text, str) else None


class ClipsTheSummary(Good):
    async def summarize(self, messages):
        got = await super().summarize(messages)
        return got[:500] if got else got


class Blank(Good):
    async def summarize(self, messages):
        return "   "


class Nested(Good):
    def summarize(self, messages):
        async def inner():
            return await super(Nested, self).summarize(messages)

        async def outer():
            return inner()

        return outer()


class Mutates(Good):
    async def summarize(self, messages):
        out = await super().summarize(messages)
        messages.append({"role": "user", "content": "x"})
        return out


class Chance(Good):
    async def summarize(self, messages):
        out = await super().summarize(messages)
        return None if out is None else out + str(random.random())


class Counts(Good):
    n = 0

    async def summarize(self, messages):
        out = await super().summarize(messages)
        type(self).n += 1
        return None if out is None else f"{out}#{self.n}"


class SendsMedia(Good):
    @staticmethod
    def _view(messages):
        return json.dumps(messages)


class Truncates(Good):
    @staticmethod
    def _view(messages):
        return Good._view(messages[-3:])


class TrustsEngine(Good):
    async def summarize(self, messages):
        fn = self._engine.asummarize_messages
        return await fn([{"role": "user", "content": self._view(messages)}])


class TextOnly(Good):
    @staticmethod
    def _view(messages):
        return "\n".join(f"{m.get('role')}: {m.get('content') or ''}" for m in messages)


class Echoes(Good):
    async def summarize(self, messages):
        out = await super().summarize(messages)
        return None if out is None else out + "\n" + self._view(messages)


class SwallowsFailure(Good):
    async def summarize(self, messages):
        try:
            return await super().summarize(messages)
        except Exception:
            return None


class StaysBroken(Good):
    failed = False

    async def summarize(self, messages):
        if self.failed:
            return None
        try:
            return await super().summarize(messages)
        except Exception:
            self.failed = True
            raise


class SharedState(Good):
    async def summarize(self, messages):
        self.last = self._view(messages)
        await self._engine.asummarize_messages([])
        return await self._engine.asummarize_messages([{"role": "user", "content": self.last}])


class StopsCallingTheModel(Good):
    """Declares it asks a model and, after a regression, silently drops every history."""

    async def summarize(self, messages):
        return None


class DropThatCallsTheModel(Good):
    USES = frozenset()


class DropWithoutAnEngine:
    USES = frozenset()

    def summarize(self, messages):
        return None


class SaysNothingAboutIt:
    def summarize(self, messages):
        return None


class DeclaresAModelButTakesNone:
    USES = frozenset({"model.call"})

    def summarize(self, messages):
        return None


class DeclaresABudgetAndNoModelCall:
    """A drop that takes a max_input_tokens option: it declares an input budget with nothing to apply it to."""

    USES = frozenset()

    def __init__(self, max_input_tokens=None):
        self.max_input_tokens = max_input_tokens

    def summarize(self, messages):
        return None


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(SummarizerSubject(cls, cls.__name__), [inv_id]))[2]


from mas.library.standard.plugins.context.summarizer import LlmSummarizer  # noqa: E402


class BudgetIgnored(LlmSummarizer):
    def __init__(self, model=None, instructions=None, max_input_tokens=None):
        super().__init__(model, instructions, None if max_input_tokens is None else max_input_tokens)
        self.max_input_tokens = None


class KeepsOldest(LlmSummarizer):
    """Cuts from the wrong end: the newest messages are the ones left out."""

    async def summarize(self, messages):
        if self.max_input_tokens is not None:
            messages = messages[: max(1, self.max_input_tokens // 150)]
        return await super().summarize(messages)


class BudgetAnyValue(LlmSummarizer):
    def __init__(self, model=None, instructions=None, max_input_tokens=None):
        super().__init__(model, instructions)
        self.max_input_tokens = max_input_tokens


class NoRoomStillCalls(LlmSummarizer):
    async def summarize(self, messages):
        if self.max_input_tokens is not None and self.max_input_tokens < 20:
            self.max_input_tokens = 1000
        return await super().summarize(messages)


class SilentTrim(LlmSummarizer):
    """Trims, and says nothing."""

    def pop_limit_events(self):
        super().pop_limit_events()
        return []


class NoErrorMode(LlmSummarizer):
    """Takes on_overflow and trims whatever it says."""

    def __init__(self, model=None, instructions=None, max_input_tokens=None, on_overflow="trim"):
        super().__init__(model, instructions, max_input_tokens, "trim")


class SilentNoEngine(LlmSummarizer):
    """Drops the history for want of an engine, and says nothing."""

    def _unavailable(self, reason):
        return None


class NoEngineKeepsGoing(LlmSummarizer):
    """Takes on_overflow=error and still drops the history when there is no engine."""

    def _unavailable(self, reason):
        self.on_overflow = "trim"
        try:
            return super()._unavailable(reason)
        finally:
            self.on_overflow = "error"


MUTANTS = [
    (SilentNoEngine, "SM-12"),
    (NoEngineKeepsGoing, "SM-12"),
    (SilentTrim, "SM-12"),
    (NoErrorMode, "SM-12"),
    (BudgetIgnored, "SM-12"),
    (KeepsOldest, "SM-12"),
    (BudgetAnyValue, "SM-12"),
    (NoRoomStillCalls, "SM-12"),
    (Blank, "SM-01"),
    (Nested, "SM-01"),
    (Mutates, "SM-02"),
    (Chance, "SM-03"),
    (Counts, "SM-03"),
    (SendsMedia, "SM-04"),
    (Truncates, "SM-05"),
    (TrustsEngine, "SM-06"),
    (SharedState, "SM-07"),
    (TextOnly, "SM-08"),
    (Echoes, "SM-09"),
    (SwallowsFailure, "SM-10"),
    (StaysBroken, "SM-10"),
    (BareInstruction, "SM-11"),
    (ClipsTheSummary, "SM-11"),
    (DropThatCallsTheModel, "SM-01"),
    (SaysNothingAboutIt, "SM-01"),
    (DeclaresABudgetAndNoModelCall, "SM-12"),
]

# a summarizer that declares a model call and stops making it fails every check of that call, it is not excused
NO_MODEL_CALL = ["SM-05", "SM-06", "SM-07", "SM-08", "SM-10", "SM-11"]


@pytest.mark.parametrize("cls", [StopsCallingTheModel, DeclaresAModelButTakesNone])
@pytest.mark.parametrize("inv_id", NO_MODEL_CALL)
def test_a_summarizer_that_declares_a_model_and_makes_no_call_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_declared_drop_has_no_row_for_the_model_call_checks() -> None:
    rows = {r[0]: r[2] for r in run_invariants(SummarizerSubject(DropWithoutAnEngine, "drop"))}
    assert rows == {i: "ok" for i in ("SM-01", "SM-02", "SM-03", "SM-04", "SM-09", "SM-13")}
    assert {i: verdict(DropWithoutAnEngine, i) for i in NO_MODEL_CALL + ["SM-12"]} == dict.fromkeys(
        NO_MODEL_CALL + ["SM-12"], OUTSIDE
    )


def test_a_summarizer_that_does_not_say_whether_it_calls_a_model_fails() -> None:
    assert verdict(SaysNothingAboutIt, "SM-01") == "fail"


def test_good_is_correct() -> None:
    got = {i: verdict(Good, i) for i in INVARIANTS}
    assert got.pop("SM-12") == OUTSIDE  # Good declares no max_input_tokens option: no such invariant
    assert got == dict.fromkeys(got, "ok")
    assert verdict(LlmSummarizer, "SM-12") == "ok"


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    # SM-13 (the model only through the host's API) is mutation-tested in test_api_gate_model_tools_steer_catches.py
    assert {i for _, i in MUTANTS} | {"SM-13"} == set(INVARIANTS)


class TestGoodConformance(SummarizerConformance):
    plugin_class = Good
