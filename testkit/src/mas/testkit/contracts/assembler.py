#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The assembler conformance kit.

The assembler turns what a session holds (the system context, the memory seeds, the committed history, the user's
current message, the working memory) into the ``messages[]`` the model is called with. The kernel hands it a
session context, asserts that the payload pairs every tool call with its result, and records what it sent. It is the
last step before the model: what it drops must be the oldest history, never the user's message, and never half of a
tool call.

Run it from the command line, ``mas-ctl verify --plugin assembler assembler``, or in pytest::

    class TestMyAssembler(AssemblerConformance):
        plugin_class = MyAssembler
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

WINDOWS = (None, 400, 1_500, 5_000, 1_000_000)
RESERVE = 50
WORDS = "word " * 100


@dataclass
class AssemblerSubject:
    make: Callable[[], Any]
    name: str


def declared(s: AssemblerSubject) -> set[str]:
    """The optional features the assembler class declares: a method of its class, as the kernel looks for each."""
    cls = type(s.make())
    out = set()
    if callable(getattr(cls, "compact_committed_history", None)):
        out.add("compaction")
    if callable(getattr(cls, "on_pre_llm_call", None)):
        out.add("pre_call_hook")
    return out


def _turn(n: int, *, tools: int = 0, text: str = "x") -> list[dict]:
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
    return [
        [],
        _turn(1),
        [m for n in range(1, 6) for m in _turn(n)],
        [m for n in range(1, 7) for m in _turn(n, tools=n % 3, text=WORDS)],
        [m for n in range(1, 5) for m in _turn(n, tools=2, text=WORDS)],
    ]


def _ctx(history: list[dict], *, user: Any = "now", system: tuple = (), seeds: tuple = ()) -> Any:
    from mas.runtime.driver.mocks import AutoCtxAssembler

    text = user if isinstance(user, str) else "multimodal"
    return AutoCtxAssembler(
        last_user_text=text,
        last_user_content=None if isinstance(user, str) else user,
        committed_messages=copy.deepcopy(history),
        injected_context=list(system),
        memory_seeds=list(seeds),
    )


def _call(plugin: Any, ctx: Any, window: int | None) -> list[dict]:
    out = plugin.assemble_messages(
        ctx,
        manifest={},
        **({} if window is None else {"context_window": window, "completion_tokens": RESERVE}),
    )
    return asyncio.run(out) if inspect.isawaitable(out) else out


def _paired(messages: list[dict]) -> None:
    from mas.runtime.boundary.context.provider_invariant import assert_provider_payload

    assert_provider_payload(messages)


def _is_trim_refusal(exc: Exception) -> bool:
    return type(exc).__name__ == "ContextTrimmedError"


def _grid():
    return [(h, w) for h in _histories() for w in WINDOWS]


def _body(messages: list[dict]) -> list[dict]:
    """The conversation rows: without the system message and the user's current message."""
    rows = [m for m in messages if m.get("role") != "system"]
    return rows[:-1]


@invariant(
    "AS-01",
    "For any history and any window the payload is a list of role/content messages that the kernel can send: every "
    "tool call has exactly one result right after it; or the call is refused because the newest messages do not fit.",
)
def _paired_payload(s: AssemblerSubject) -> None:
    p = s.make()
    for history, window in _grid():
        try:
            got = _call(p, _ctx(history), window)
        except Exception as exc:
            assert _is_trim_refusal(exc) and window is not None, (
                f"{len(history)} rows, window {window}: raised {type(exc).__name__}: {exc}"
            )
            continue
        assert isinstance(got, list) and all(isinstance(m, dict) and "role" in m for m in got), (
            f"{len(history)} rows, window {window}: the payload is not a list of messages: {got!r:.200}"
        )
        try:
            _paired(got)
        except Exception as exc:
            raise AssertionError(f"{len(history)} rows, window {window}: {type(exc).__name__}: {exc}") from exc


@invariant(
    "AS-02",
    "The payload ends with the user's current message, whole and unchanged (text or content parts), whatever is "
    "dropped to fit.",
)
def _ends_with_user(s: AssemblerSubject) -> None:
    p = s.make()
    parts = [{"type": "text", "text": "look"}, {"type": "text", "text": "again"}]
    for user in ("now", "héllo\n" + "é" * 40, parts):
        for history, window in _grid():
            try:
                got = _call(p, _ctx(history, user=user), window)
            except Exception as exc:
                assert _is_trim_refusal(exc), f"raised {type(exc).__name__}: {exc}"
                continue
            last = got[-1]
            assert last.get("role") == "user", f"window {window}: the payload ends with role {last.get('role')!r}"
            assert last.get("content") == user, f"window {window}: the user's message came back as {last!r:.200}"


@invariant(
    "AS-03",
    "At most one system message, first; it carries every system context line and memory seed the session holds.",
)
def _system_message(s: AssemblerSubject) -> None:
    p = s.make()
    system, seeds = ("RULE-ALPHA", "RULE-BETA é"), (("k1", "VAL-ONE"), ("k2", "VAL-TWO"))
    for history in _histories():
        got = _call(p, _ctx(history, system=system, seeds=seeds), None)
        roles = [m["role"] for m in got]
        assert roles.count("system") == 1 and roles[0] == "system", f"the system messages are at {roles}"
        text = got[0]["content"]
        for needle in ("RULE-ALPHA", "RULE-BETA é", "VAL-ONE", "VAL-TWO"):
            assert needle in text, f"{needle!r} is not in the system message"
        assert text.index("RULE-ALPHA") < text.index("RULE-BETA"), "the system context lines changed order"
    bare = _call(p, _ctx(_turn(1)), None)
    assert all(m["role"] != "system" for m in bare), "a system message was made up when the session holds no context"


@invariant("AS-04", "When it all fits the window, nothing is dropped: the history comes back whole and in order.")
def _keeps_what_fits(s: AssemblerSubject) -> None:
    p = s.make()
    for history in _histories():
        for window in (None, 1_000_000):
            got = _call(p, _ctx(history), window)
            assert _body(got) == history, (
                f"window {window}: {len(history)} history rows came back as {_body(got)!r:.300}"
            )


@invariant(
    "AS-05",
    "When the window is too small, the oldest rows go first and whole tool groups go together; "
    "what is kept is the newest rows, contiguous.",
)
def _drops_oldest(s: AssemblerSubject) -> None:
    p = s.make()
    dropped_somewhere = False
    for history in _histories()[3:]:
        for window in WINDOWS[1:4]:
            try:
                got = _call(p, _ctx(history), window)
            except Exception as exc:
                assert _is_trim_refusal(exc), f"raised {type(exc).__name__}: {exc}"
                continue
            kept = _body(got)
            if len(kept) < len(history):
                dropped_somewhere = True
            assert kept == history[len(history) - len(kept) :], (
                f"window {window}: the {len(kept)} rows kept are not the newest {len(kept)} of {len(history)}"
            )
    assert dropped_somewhere, "no window of the grid (400 to 5000 tokens over long histories) made it drop anything"


@invariant(
    "AS-06",
    "It does not return a prompt larger than the window less the reserve: it drops, or it refuses with the trim error.",
)
def _within_window(s: AssemblerSubject) -> None:
    from mas.runtime.engine.llm_output_limits import estimate_prompt_tokens

    p = s.make()
    for history in _histories():
        for window in WINDOWS[1:4]:
            try:
                got = _call(p, _ctx(history), window)
            except Exception as exc:
                assert _is_trim_refusal(exc), f"raised {type(exc).__name__}: {exc}"
                continue
            size = estimate_prompt_tokens(got)
            assert size <= window - RESERVE, f"window {window}, reserve {RESERVE}: the prompt is about {size} tokens"


@invariant(
    "AS-07", "It is a function of the context: an assembler that has served other contexts answers as a fresh one."
)
def _no_hidden_state(s: AssemblerSubject) -> None:
    used = s.make()
    for history, window in _grid():
        outcome = []
        for plugin in (used, s.make()):
            try:
                outcome.append(_call(plugin, _ctx(history, system=("S",), seeds=(("k", "v"),)), window))
            except Exception as exc:
                outcome.append(type(exc).__name__)
        assert outcome[0] == outcome[1], f"{len(history)} rows, window {window}: a used assembler answers differently"


@invariant(
    "AS-08",
    "It reads the session and does not change it: the committed history, context lines and seeds are as they were.",
)
def _no_mutation(s: AssemblerSubject) -> None:
    p = s.make()
    for history in _histories():
        ctx = _ctx(history, system=("S",), seeds=(("k", "v"),))
        _call(p, ctx, None)
        assert ctx.committed_messages == history, "it rewrote the committed history"
        assert ctx.injected_context == ["S"] and ctx.memory_seeds == [("k", "v")], "it changed the system context"


@invariant(
    "AS-12",
    "The payload is the assembler's own copy: a layer that edits a message of the payload does not edit the session's "
    "committed history.",
)
def _payload_is_a_copy(s: AssemblerSubject) -> None:
    p = s.make()
    for history in _histories():
        ctx = _ctx(history)
        got = _call(p, ctx, None)
        for m in got:
            m["content"] = "TAMPERED"
            for call in m.get("tool_calls") or []:
                call["id"] = "TAMPERED"
        assert ctx.committed_messages == history, "the payload shares its messages with the committed history"


@invariant("AS-09", "A session with nothing to say still gives a payload the provider can take (never an empty list).")
def _never_empty(s: AssemblerSubject) -> None:
    p = s.make()
    for window in (None, 1_000_000):
        got = _call(p, _ctx([], user=""), window)
        assert got, "an empty session was assembled into no message"
        _paired(got)


@invariant("AS-10", "The model sees conversation only: no kernel bookkeeping key rides on a message.")
def _no_bookkeeping(s: AssemblerSubject) -> None:
    allowed = {"role", "content", "tool_calls", "tool_call_id", "name"}
    p = s.make()
    history = _turn(1) + _turn(2, tools=2)
    for row in history:
        row["mas"] = {"pin_policy": "never", "section_id": "SECRET-SECTION", "source": "internal"}
    got = _call(p, _ctx(history), None)
    for m in got:
        extra = set(m) - allowed
        assert not extra, f"a message carries the keys {sorted(extra)}"
    assert "SECRET-SECTION" not in repr(got), "chunk bookkeeping reached the model"


@invariant("AS-11", "Compacting committed history keeps the next assembly sendable and ending with the user's message.")
def _compaction(s: AssemblerSubject) -> None:
    p = s.make()
    compact = p.compact_committed_history
    for history in _histories():
        ctx = _ctx(history)
        out = compact(ctx, manifest={})
        if inspect.isawaitable(out):
            asyncio.run(out)
        got = _call(p, ctx, None)
        _paired(got)
        assert got[-1] == {"role": "user", "content": "now"}, f"after compaction the payload ends with {got[-1]!r}"


@invariant(
    "AS-13",
    "What the assembler leaves on the session for telemetry tells the truth: nothing reported when nothing was "
    "dropped, the number of dropped messages when some were, and the context parts as a list of plain records.",
)
def _telemetry_side_channels(s: AssemblerSubject) -> None:
    p = s.make()
    long = _histories()[3]
    reused = _ctx(long)  # one session assembled again and again, as the kernel does: a drop must not stay reported
    cases = [(h, w, None) for h, w in _grid()] + [(long, w, reused) for w in (1_000_000, 400, None, 1_500, 400, 5_000)]
    for history, window, session in cases:
        ctx = session or _ctx(history)
        ctx.context_usage_trimmed = {}  # the kernel clears it before every assembly
        try:
            got = _call(p, ctx, window)
        except Exception as exc:
            assert _is_trim_refusal(exc), f"raised {type(exc).__name__}: {exc}"
            continue
        where = f"{len(history)} rows, window {window}"
        report, parts = ctx.context_usage_trimmed, ctx.context_usage_parts
        assert isinstance(report, dict), f"{where}: the trim report is a {type(report).__name__}, not a dict"
        assert isinstance(parts, list) and all(isinstance(x, dict) for x in parts), (
            f"{where}: the context parts are {parts!r:.100}, not a list of records"
        )
        try:
            json.dumps([report, parts])
        except (TypeError, ValueError) as exc:
            raise AssertionError(f"{where}: the telemetry left on the session is not plain data: {exc}") from exc
        dropped = len(history) - len(_body(got))
        if dropped == 0:
            assert not report, f"{where}: nothing was dropped and the trim report says {report}"
        else:
            assert report.get("dropped_messages") == dropped, (
                f"{where}: {dropped} messages were dropped and the trim report says {report}"
            )


def _hook(plugin: Any, messages: list[dict]) -> Any:
    data = {"messages": copy.deepcopy(messages)}
    out = plugin.on_pre_llm_call(data)
    return asyncio.run(out) if inspect.isawaitable(out) else out


@invariant(
    "AS-14",
    "The older pre-call hook (on_pre_llm_call over a messages list) also gives a payload the kernel can send: the "
    "same dict with a messages list that ends with the user's message unchanged, every tool call paired with its "
    "result, no system message beyond one, and the same answer from a fresh instance.",
)
def _legacy_hook(s: AssemblerSubject) -> None:
    p = s.make()
    user = {"role": "user", "content": "now: the question that must stay last"}
    for history in _histories():
        for system in ([], [{"role": "system", "content": "RULE-ALPHA"}]):
            sent = [*system, *copy.deepcopy(history), copy.deepcopy(user)]
            try:
                got = _hook(p, sent)
                again = _hook(s.make(), sent)
            except Exception as exc:
                raise AssertionError(
                    f"{len(history)} rows: on_pre_llm_call raised {type(exc).__name__}: {exc}"
                ) from exc
            assert isinstance(got, dict) and isinstance(got.get("messages"), list), (
                f"{len(history)} rows: the hook answered {type(got).__name__} without a messages list"
            )
            messages = got["messages"]
            assert all(isinstance(m, dict) and "role" in m for m in messages), "a message with no role"
            assert messages and messages[-1] == user, (
                f"the payload ends with {messages[-1:]!r:.150}, not the user's message"
            )
            assert sum(m["role"] == "system" for m in messages) <= 1, "more than one system message"
            if system:
                assert messages[0]["role"] == "system" and "RULE-ALPHA" in str(messages[0]["content"]), (
                    "the system message was lost"
                )
            try:
                _paired(messages)
            except Exception as exc:
                raise AssertionError(f"{len(history)} rows: {type(exc).__name__}: {exc}") from exc
            assert again["messages"] == messages, f"{len(history)} rows: a fresh instance answers differently"


def run_invariants(subject: AssemblerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("assembler", declared(subject)))


class AssemblerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> AssemblerSubject:
        return AssemblerSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("assembler", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
