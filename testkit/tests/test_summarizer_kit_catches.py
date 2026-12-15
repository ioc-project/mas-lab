#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The summarizer kit is mutation-tested: each broken summarizer turns its named invariant red; registered pass."""

from __future__ import annotations

import json
import random

import pytest
from mas.runtime.registry import get_registry
from mas.testkit.contracts.summarizer import INVARIANTS, SummarizerConformance, SummarizerSubject, run_invariants


class Good:
    """Reads the messages as text, asks the engine, and answers its text or nothing."""

    def __init__(self) -> None:
        self._engine = None

    def bind_engine(self, engine, **_):
        self._engine = engine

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


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(SummarizerSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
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
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SummarizerConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "summarizer")


KNOWN = {
    (
        "llm",
        "SM-08",
    ): "the summary call shows the model the text of each message only: a tool call with no text is a bare role line"
}


@pytest.mark.parametrize("inv_id", list(INVARIANTS))
@pytest.mark.parametrize("name", _registered())
def test_registered_summarizer_holds(name: str, inv_id: str, request: pytest.FixtureRequest) -> None:
    if (name, inv_id) in KNOWN:
        request.applymarker(pytest.mark.xfail(strict=True, reason=KNOWN[(name, inv_id)]))
    cls = get_registry().resolve_by_type("summarizer", name).load_class()
    (row,) = run_invariants(SummarizerSubject(cls, name), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
