#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The summarizer conformance kit.

A summarizer is the sub-plugin of a summarising context manager that turns the older turns of a history into summary
text, or answers ``None`` to drop them. The context manager owns recency and the cache; the summarizer only reads the
messages it is given and answers text, or nothing. ``summarize`` may be a plain function or ``async def``.

A summarizer that calls a model is given a recording engine (``bind_engine``) that answers from the prompt it receives,
so the kit can see what the summary call was made of. A summarizer declares which kind it is with the class attribute
``USES``: ``frozenset({"model.call"})`` (it asks a model, through the ``model.call`` the host gives it; it takes an
engine and every model-call check applies, and fails if the call is not made) or an empty set (a drop: it makes no model
call, the kit checks that, and the model-call checks are not part of its contract). A summarizer with no ``USES``
fails. One that takes a ``max_input_tokens`` option is held to the input budget invariant.

Run it from the command line, ``mas-ctl verify --plugin summarizer llm``, or in pytest::

    class TestMySummarizer(SummarizerConformance):
        plugin_class = MySummarizer
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

MEDIA = "QkFTRTY0LU1FRElBLVBBWUxPQUQ"  # a payload no summary may carry


class Engine:
    """What a model-calling summarizer is bound to: it records each prompt and answers from it.

    ``answer`` is what it says: a function of the prompt text by default, or a fixed value (also a non-text one)."""

    model = "kit-model"

    def __init__(self, answer: Any = None) -> None:
        self.prompts: list[list[dict[str, Any]]] = []
        self._answer = answer

    def _say(self, prompt: list[dict[str, Any]]) -> Any:
        self.prompts.append(copy.deepcopy(prompt))
        if self._answer is not None:
            return self._answer() if callable(self._answer) else self._answer
        return "SUMMARY-" + hashlib.sha1(json.dumps(prompt, sort_keys=True, default=str).encode()).hexdigest()[:10]

    async def asummarize_messages(self, prompt: list[dict[str, Any]], *, model: str | None = None) -> Any:
        await asyncio.sleep(0)
        got = self._say(prompt)
        await asyncio.sleep(0)
        return got

    def summarize_messages(self, prompt: list[dict[str, Any]], *, model: str | None = None) -> Any:
        return self._say(prompt)


@dataclass
class SummarizerSubject:
    make: Callable[..., Any]  # called with no argument, or with the options of the summarizer (max_input_tokens)
    name: str
    engines: list[Engine] = field(default_factory=list)

    def plain(self) -> Any:
        """A fresh summarizer, as it is made."""
        return self.make()

    def calls_model(self) -> bool:
        """What the summarizer declares: it asks a model, or it makes no model call (a drop)."""
        from mas.runtime.boundary.apis import declared_uses

        cls = type(self.make())
        assert hasattr(cls, "USES"), "the summarizer must declare what it uses: USES = frozenset({'model.call'}) or ()"
        return "model.call" in declared_uses(cls, "summarizer")

    def bound(self, answer: Any = None) -> tuple[Any, Engine]:
        """A fresh summarizer bound to a recording engine.

        Only for a summarizer that declares a model call (``USES`` has ``model.call``): the checks of what the summary
        call is made of are not part of the contract of a drop, and ``_declares_no_call`` checks its declaration
        instead. A summarizer that declares a model call and takes no engine fails."""
        assert self.calls_model(), "the kit asked a summarizer that declares no model call for its summary call"
        plugin = self.make()
        bind = getattr(plugin, "bind_engine", None)
        assert callable(bind), "it declares it calls a model (USES has model.call) but takes no engine (bind_engine)"
        engine = Engine(answer)
        bind(engine)
        return plugin, engine

    def called(self, engine: Engine) -> None:
        """A summarizer that declares a model call and made none, for a history to summarize, fails."""
        assert engine.prompts, "it declares it calls a model (USES has model.call) but made no model call"


def declared(s: SummarizerSubject) -> set[str]:
    """The optional features the summarizer class declares: ``USES``, and a ``max_input_tokens`` option."""
    plugin = s.make()
    out = set()
    from mas.runtime.boundary.apis import declared_uses

    if "model.call" in declared_uses(type(plugin), "summarizer"):
        out.add("model_call")
    if "max_input_tokens" in inspect.signature(type(plugin)).parameters:
        out.add("input_budget")
    return out


def _turn(n: int, *, tools: bool = False, parts: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "user", "content": f"MARK-{n}-ask é密🔑"}]
    if parts:
        out[0]["content"] = [
            {"type": "text", "text": f"MARK-{n}-ask with a picture"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{MEDIA}"}},
            {"type": "input_audio", "input_audio": {"data": MEDIA, "format": "wav"}},
        ]
    if tools:
        out.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": f"c{n}", "type": "function", "function": {"name": f"fetch_MARK_{n}", "arguments": "{}"}}
                ],
            }
        )
        out.append({"role": "tool", "tool_call_id": f"c{n}", "content": f"MARK-{n}-tool-result"})
    out.append({"role": "assistant", "content": f"MARK-{n}-answer " + "word " * 50})
    return out


def histories() -> list[list[dict[str, Any]]]:
    return [
        [],
        _turn(1),
        [m for n in range(1, 6) for m in _turn(n)],
        [m for n in range(1, 5) for m in _turn(n, tools=True)],
        [m for n in range(1, 4) for m in _turn(n, parts=True)],
        [m for n in range(1, 8) for m in _turn(n, tools=n % 2 == 0, parts=n % 3 == 0)],
        [{"role": "user", "content": ""}, {"role": "assistant", "content": "MARK-9-short"}],
    ]


def _resolve(out: Any) -> Any:
    """What ``summarize`` answered, awaited once when it is awaitable."""
    if inspect.isawaitable(out):

        async def go() -> Any:
            return await out

        out = asyncio.run(go())
    return out


def _summarize(plugin: Any, messages: list[dict[str, Any]]) -> Any:
    return _resolve(plugin.summarize(copy.deepcopy(messages)))


def _instances(s: SummarizerSubject):
    """The summarizer as it is made, and bound to an engine when it takes one."""
    yield "plain", s.plain(), None
    if s.calls_model():
        plugin, engine = s.bound()
        yield "bound", plugin, engine


def _declares_no_call(s: SummarizerSubject) -> None:
    """A summarizer that declares it makes no model call makes none, even when it could be given an engine."""
    plugin = s.make()
    engine = Engine()
    bind = getattr(plugin, "bind_engine", None)
    if callable(bind):
        bind(engine)
    for h in histories():
        _summarize(plugin, h)
    assert not engine.prompts, "it declares it makes no model call (USES has no model.call) but made one"


@invariant("SM-01", "It answers text with something in it or None (drop), for any history; an awaited answer is final.")
def _answers(s: SummarizerSubject) -> None:
    if not s.calls_model():
        _declares_no_call(s)
    for label, plugin, _ in _instances(s):
        for h in histories():
            got = _summarize(plugin, h)
            assert not inspect.isawaitable(got), f"{label}: the answer is still awaitable after one await"
            assert got is None or isinstance(got, str), f"{label}: it answered a {type(got).__name__}, not text or None"
            assert got is None or got.strip(), f"{label}: it answered blank text {got!r}; a drop is None"


@invariant("SM-02", "It leaves the messages it is given as they were.")
def _no_mutation(s: SummarizerSubject) -> None:
    for label, plugin, _ in _instances(s):
        for h in histories():
            given = copy.deepcopy(h)
            _resolve(plugin.summarize(given))
            assert given == h, f"{label}: it changed the messages it was given"


@invariant("SM-03", "It is a function of the messages: after other summaries, it answers what a fresh summarizer does.")
def _no_hidden_state(s: SummarizerSubject) -> None:
    for label in ("plain", "bound"):
        if label == "bound" and not s.calls_model():
            continue
        used = s.plain() if label == "plain" else s.bound()[0]
        for h in histories() + histories()[::-1]:
            fresh = s.plain() if label == "plain" else s.bound()[0]
            assert _summarize(used, h) == _summarize(fresh, h), (
                f"{label}: a summarizer that has made other summaries answers a history differently"
            )


def _prompt_text(engine: Engine) -> str:
    return json.dumps(engine.prompts, ensure_ascii=False)


@invariant("SM-04", "No media payload reaches the summary call or the summary: a summary is text.")
def _no_media(s: SummarizerSubject) -> None:
    media = [h for h in histories() if MEDIA in json.dumps(h)]
    assert media, "the kit has no history with media"
    for label, plugin, engine in _instances(s):
        for h in media:
            got = _summarize(plugin, h)
            assert MEDIA not in (got or ""), f"{label}: the summary carries a media payload"
        if engine is not None:
            assert MEDIA not in _prompt_text(engine), "a media payload was sent to the model in the summary call"


@invariant("SM-05", "Every message of the history reaches the summary call, in order: nothing is cut before it.")
def _nothing_dropped(s: SummarizerSubject) -> None:
    plugin, engine = s.bound()
    for h in histories():
        engine.prompts.clear()
        _summarize(plugin, h)
        if not h:
            continue
        s.called(engine)
        sent = json.dumps(engine.prompts[-1], ensure_ascii=False)
        at = -1
        for n, marker in enumerate(m for m in _markers(h)):
            pos = sent.find(marker, at + 1)
            assert pos >= 0, f"message text {marker!r} (#{n}) never reached the summary call"
            at = pos


def _markers(h: list[dict[str, Any]]) -> list[str]:
    out = []
    for m in h:
        c = m.get("content")
        text = c if isinstance(c, str) else " ".join(p.get("text", "") for p in c or [] if isinstance(p, dict))
        out += [w for w in text.split() if w.startswith("MARK-")]
    return out


@invariant("SM-06", "An answer of the model that is not text, or is blank, is a drop (None); text is kept.")
def _engine_answers(s: SummarizerSubject) -> None:
    h = histories()[2]
    plugin, engine = s.bound("  kept text  ")
    got = _summarize(plugin, h)
    s.called(engine)
    assert isinstance(got, str) and "kept text" in got, f"the model answered text and the summary is {got!r}"
    for bad in (42, {"a": 1}, ["x"], "", "   \n\t", b"bytes", 1.5, True):
        plugin, _ = s.bound(lambda bad=bad: bad)
        got = _summarize(plugin, h)
        assert got is None, f"the model answered {bad!r} and the summary is {got!r}, not a drop"


@invariant("SM-07", "Summaries made at the same time do not mix: each is the one its own messages give.")
def _concurrent(s: SummarizerSubject) -> None:
    plugin, engine = s.bound()
    hs = [h for h in histories() if h]
    solo = [_summarize(plugin, h) for h in hs]
    s.called(engine)

    async def together() -> list[Any]:
        async def one(h: list[dict[str, Any]]) -> Any:
            out = plugin.summarize(copy.deepcopy(h))
            return await out if inspect.isawaitable(out) else out

        return list(await asyncio.gather(*(one(h) for h in hs)))

    for round_ in range(3):
        got = asyncio.run(together())
        assert got == solo, f"round {round_}: summaries made together differ from the same summaries made one by one"


def _history_text(h: list[dict[str, Any]]) -> str:
    """The text a history holds: what a summary of it replaces."""
    out = []
    for m in h:
        c = m.get("content")
        out.append(c if isinstance(c, str) else " ".join(p.get("text", "") for p in c or [] if isinstance(p, dict)))
    return " ".join(out)


@invariant("SM-08", "The tool calls of the history, not only the text of its messages, reach the summary call.")
def _tool_calls_seen(s: SummarizerSubject) -> None:
    plugin, engine = s.bound()
    with_tools = [h for h in histories() if any(m.get("tool_calls") for m in h)]
    assert with_tools, "the kit has no history with tool calls"
    for h in with_tools:
        engine.prompts.clear()
        _summarize(plugin, h)
        s.called(engine)
        sent = json.dumps(engine.prompts[-1], ensure_ascii=False)
        for m in h:
            for call in m.get("tool_calls") or []:
                name = call["function"]["name"]
                assert name in sent, f"the call to {name} was in the history and never reached the summary call"


@invariant("SM-09", "A summary is shorter than the text it replaces: a long history is not answered with itself.")
def _bounded(s: SummarizerSubject) -> None:
    long = [h for h in histories() if len(_history_text(h)) >= 600]
    assert long, "the kit has no long history"
    for label, plugin, _ in _instances(s):
        for h in long:
            got = _summarize(plugin, h)
            if got is not None:
                assert len(got) < len(_history_text(h)), (
                    f"{label}: a summary of {len(_history_text(h))} characters of text is {len(got)} characters long"
                )


@invariant("SM-10", "A model that fails is a failure the summarizer raises, not a drop; the next summary is as usual.")
def _failure_visible(s: SummarizerSubject) -> None:
    h = histories()[2]
    for failure in (RuntimeError("model down"), TimeoutError("slow"), ValueError("bad prompt")):
        state = {"fail": True}

        def answer(failure: Exception = failure, state: dict = state) -> str:
            if state["fail"]:
                raise failure
            return "recovered summary"

        plugin, engine = s.bound(answer)
        try:
            got = _summarize(plugin, h)
        except Exception as exc:  # noqa: BLE001 - any error is a visible failure
            assert not isinstance(exc, AssertionError), f"it failed with an assertion: {exc}"
        else:
            s.called(engine)
            raise AssertionError(f"the model raised {failure!r} and the summarizer answered {got!r}")
        state["fail"] = False
        again = _summarize(plugin, h)
        assert isinstance(again, str) and "recovered summary" in again, (
            f"after a failure the next summary is {again!r}, not the model's text"
        )


_KEEP_WORDS = ("fact", "decision", "identifier", "name", "number", "detail", "entit", "commitment")


@invariant(
    "SM-11",
    "What a later turn needs survives: the summary call tells the model to keep the facts, decisions and identifiers, and the model's summary comes back whole, every identifier and number of it, however long.",  # noqa: E501
)
def _keeps_what_matters(s: SummarizerSubject) -> None:
    plugin, engine = s.bound()
    _summarize(plugin, histories()[2])
    s.called(engine)
    system = " ".join(
        str(m.get("content") or "") for m in engine.prompts[-1] if isinstance(m, dict) and m.get("role") == "system"
    ).lower()
    assert system.strip(), "the summary call carries no instruction (no system message)"
    named = [w for w in _KEEP_WORDS if w in system]
    assert len(named) >= 2, f"the instruction to the model names too little of what to keep ({named}): {system[:80]!r}"
    facts = (
        "Order ORD-4821 shipped to Zoë on 2026-03-09 (total 1,234.50 EUR). "
        "Decision: refund 12.50 EUR to card **** 4242. "
        + "Filler sentence about the weather. " * 120
        + "Open item: ticket TAIL-9 is owed to ana@example.org."
    )
    plugin, _ = s.bound(lambda: facts)
    got = _summarize(plugin, histories()[2])
    assert isinstance(got, str), f"the model answered a summary and the result is {got!r}"
    for token in ("ORD-4821", "Zoë", "2026-03-09", "1,234.50", "12.50", "4242", "TAIL-9", "ana@example.org"):
        assert token in got, f"the model's summary named {token!r} and the result lost it"
    assert got.strip() == facts.strip(), "the model's summary came back altered"


def _budget_decisions_are_visible(s: SummarizerSubject, history: list[dict[str, Any]]) -> None:
    """A trim leaves an event naming the limit and what was left out; ``on_overflow="error"`` raises with the
    numbers instead; a value that is neither ``trim`` nor ``error`` is refused. Checked for a summarizer that takes
    ``on_overflow`` (the option that makes the decision visible)."""
    try:
        takes = "on_overflow" in inspect.signature(s.make).parameters
    except (TypeError, ValueError):
        takes = False
    if not takes:
        return
    plugin = s.make(max_input_tokens=700)  # type: ignore[call-arg]
    engine = Engine()
    plugin.bind_engine(engine)
    _summarize(plugin, history)
    pop = getattr(plugin, "pop_limit_events", None)
    assert callable(pop), "it takes on_overflow but has no pop_limit_events: a trim would leave no event"
    events = pop()
    trims = [e for e in events if e.get("action") == "trim"]
    assert trims, f"max_input_tokens=700 cut the history and left no event: {events}"
    event = trims[0]
    assert event.get("limit") == "summary_input_tokens" and event.get("limit_value") == 700, event
    assert int(event.get("left_out") or 0) > 0, f"the trim event does not say what was left out: {event}"
    assert not pop(), "an event was reported twice"
    strict = s.make(max_input_tokens=700, on_overflow="error")  # type: ignore[call-arg]
    engine = Engine()
    strict.bind_engine(engine)
    try:
        _summarize(strict, history)
    except Exception as exc:
        assert "700" in str(exc), f"the overflow error does not name the limit: {exc}"
        assert not engine.prompts, "on_overflow=error still made the model call"
    else:
        raise AssertionError("on_overflow=error trimmed the history instead of raising")
    _no_summary_is_visible(s, history)
    try:
        s.make(max_input_tokens=700, on_overflow="ignore")  # type: ignore[call-arg]
    except ValueError:
        return
    raise AssertionError("on_overflow='ignore' was accepted")


def _no_summary_is_visible(s: SummarizerSubject, history: list[dict[str, Any]]) -> None:
    """With no engine bound there is no summary: every such drop leaves an event (action ``drop``, a reason), and
    ``on_overflow=error`` raises instead, naming the cause."""
    unbound = s.make(max_input_tokens=700)  # type: ignore[call-arg]
    for _ in range(2):
        assert _summarize(unbound, history) is None, "with no engine it still answered a summary"
    drops = [e for e in unbound.pop_limit_events() if e.get("action") == "drop"]
    assert len(drops) == 2, f"two summaries dropped for want of an engine left {len(drops)} event(s): {drops}"
    assert all(e.get("reason") for e in drops), f"a drop event does not say why: {drops}"
    strict = s.make(max_input_tokens=700, on_overflow="error")  # type: ignore[call-arg]
    try:
        _summarize(strict, history)
    except Exception as exc:
        assert "engine" in str(exc), f"the error does not name the cause (no engine): {exc}"
    else:
        raise AssertionError("on_overflow=error dropped the history with no engine instead of raising")


def _with_budget(s: SummarizerSubject, tokens: Any) -> Any:
    """A fresh summarizer bound to a recording engine, made with ``max_input_tokens=tokens`` (a declared option)."""
    plugin = s.make(max_input_tokens=tokens)
    engine = Engine()
    bind = getattr(plugin, "bind_engine", None)
    assert callable(bind), "it declares a max_input_tokens option and takes no engine (bind_engine) to apply it to"
    bind(engine)
    return plugin, engine


@invariant(
    "SM-12",
    "With max_input_tokens set, the summary call is never larger than it (instruction included), the newest messages "
    "are the ones kept and the call says some were left out; a history that fits is sent whole; a budget with no room "
    "drops (None) instead of overrunning; a budget that is not an integer >= 1 is refused; and a trim leaves an event "
    "(limit, value, what was left out) while on_overflow=error raises with the numbers.",
)
def _budget(s: SummarizerSubject) -> None:
    from mas.runtime.engine.llm_output_limits import estimate_prompt_tokens

    history = [m for n in range(1, 41) for m in _turn(n)]
    whole = estimate_prompt_tokens(
        [{"role": "system", "content": "x" * 300}, {"role": "user", "content": _history_text(history)}]
    )
    for budget in (700, 1200):
        assert budget < whole, "the kit's history is too short to be over its budget"
        plugin, engine = _with_budget(s, budget)
        _summarize(plugin, history)
        assert engine.prompts, f"max_input_tokens={budget}: it declares the option and made no model call"
        sent = engine.prompts[-1]
        got = estimate_prompt_tokens(sent)
        assert got <= budget, f"max_input_tokens={budget}: the summary call is about {got} tokens"
        text = json.dumps(sent, ensure_ascii=False)
        assert "MARK-40-" in text, f"max_input_tokens={budget}: the newest message did not reach the call"
        assert "MARK-1-" not in text, f"max_input_tokens={budget}: the oldest message was kept over the newest"
        assert "left out" in text, f"max_input_tokens={budget}: the call does not say messages were left out"
    plugin, engine = _with_budget(s, 100000)
    _summarize(plugin, history)
    sent = json.dumps(engine.prompts[-1], ensure_ascii=False)
    assert all(m in sent for m in _markers(history)), "a history within the budget was cut"
    one = [{"role": "user", "content": "MARK-1-" + "long " * 4000}]
    plugin, engine = _with_budget(s, 400)
    _summarize(plugin, one)
    assert engine.prompts and estimate_prompt_tokens(engine.prompts[-1]) <= 400, (
        "a single long message overran the budget"
    )
    plugin, engine = _with_budget(s, 1)
    assert _summarize(plugin, history) is None and not engine.prompts, "a budget with no room still called the model"
    _budget_decisions_are_visible(s, history)
    for bad in (0, -5, True, 2.5, "9"):
        try:
            s.make(max_input_tokens=bad)
        except ValueError:
            continue
        raise AssertionError(f"max_input_tokens={bad!r} was accepted")


@invariant(
    "SM-13",
    "The model is reached only through the model.call the host gives the summarizer: an API it did not declare is "
    "refused with a typed error and one trace event and no model call is made, and the plugin keeps no reference to "
    "the engine.",
)
def _model_only_through_the_host_api(s: SummarizerSubject) -> None:
    from mas.runtime.boundary.apis import declared_uses
    from mas.runtime.boundary.model_doors import engine_summary_call
    from mas.testkit.contracts.base import probe_undeclared

    cls = type(s.make())
    engine = Engine()
    door = engine_summary_call(engine)
    assert door is not None, "the kit's engine has no summary call"
    for declared_set in (declared_uses(cls, "summarizer"), frozenset()):
        bad = probe_undeclared(
            "summarizer",
            cls.__name__,
            declared_set,
            {"model.call": door},
            args={"model.call": (([{"role": "user", "content": "x"}],), {})},
            probe=lambda: tuple(map(json.dumps, engine.prompts)),
        )
        assert not bad, "; ".join(bad)
    if s.calls_model():
        plugin, bound = s.bound()
        held = [v for v in vars(plugin).values() if v is bound]
        assert not held, "it keeps the engine it was bound to: the model is then reachable by another path"
    else:
        plugin = s.make()
        engine = Engine()
        bind = getattr(plugin, "bind_engine", None)
        if callable(bind):
            bind(engine)
        assert not [v for v in vars(plugin).values() if v is engine], "it declares no model.call and keeps the engine"


def run_invariants(subject: SummarizerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("summarizer", declared(subject)))


class SummarizerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self, **options):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class(**options)

    def _subject(self) -> SummarizerSubject:
        return SummarizerSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("summarizer", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
