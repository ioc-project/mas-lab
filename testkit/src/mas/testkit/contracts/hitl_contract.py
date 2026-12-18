#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The HITL contract conformance kit.

A tool that needs a human raises a signal; the wrapper hands it to the agent's HITL contract, ``request_approval(...)``,
which asks and returns ``{"choice": <str>}`` (``steering`` optional) to resume the agent. A contract either answers by
itself (an unattended run) or waits until a person answers through a registry and ends when nobody does (``timeout``).

For a contract that waits, the kit plays the person: it finds the registry the plugin registers requests in (its
``_registry``, with ``get_pending`` and ``resolve``) and answers through it. A contract that declares
``hitl.answer_by_itself`` (in ``USES``) is asked as it is (and fails if it does not answer at once): the invariants
about a person answering are not in its contract (``catalog/applies.d/hitl_contract.yaml``), and the ones that can
run (the shape of the answer, that it is its own for each request, that requests at the same time do not mix) do.
One that waits and shows no registry, or that answers at once without declaring it, fails: it does not offer what a
person answers through.

Run it from the command line, ``mas-ctl verify --plugin hitl_contract registry``, or in pytest::

    class TestMyContract(HitlContractConformance):
        plugin_class = MyContract
"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

QUESTION_TYPES = ("CONFIRM", "FREE_FORM", "MULTIPLE_CHOICE", "MULTI_SELECT", "FORM")
ANSWERS = (
    ("yes", ""),
    ("no", "do it later"),
    ("é密🔑", "steer: é\nline two"),
    ("x" * 5000, "y" * 5000),
    ("", "only steering"),
)


def registry_of(plugin: Any) -> Any | None:
    """The registry a waiting contract registers requests in, when it has one the kit can answer through."""
    reg = getattr(plugin, "_registry", None)
    return reg if reg is not None and all(callable(getattr(reg, a, None)) for a in ("get_pending", "resolve")) else None


@dataclass
class HitlContractSubject:
    make: Callable[[], Any]
    name: str


@dataclass
class Asked:
    """A request being asked in a thread."""

    key: tuple[str, str, int]
    thread: threading.Thread | None
    box: list[Any] = field(default_factory=list)
    error: list[BaseException] = field(default_factory=list)

    def result(self, wait: float = 5.0) -> Any:
        assert self.thread is not None
        self.thread.join(wait)
        assert not self.thread.is_alive(), f"request {self.key} did not end within {wait} s"
        if self.error:
            raise self.error[0]
        return self.box[0]


def ask(plugin: Any, *, key: tuple[str, str, int] | None = None, **over: Any) -> Asked:
    """Start ``request_approval`` in a thread so a person (the kit) can answer it."""
    session, agent, cid = key or (f"kit-{uuid.uuid4().hex}", "agent-a", 1)
    kw: dict[str, Any] = {
        "question": "Proceed with the tool?",
        "session_id": session,
        "requesting_user_id": "user-1",
        "agent_id": agent,
        "correlation_id": cid,
        "question_type": "CONFIRM",
        "choices": ["yes", "no"],
        "context_data": {"tool": "t", "n": [1, 2]},
        "timeout": 5.0,
    } | over
    asked = Asked((session, agent, cid), None)

    def run() -> None:
        try:
            asked.box.append(plugin.request_approval(**kw))
        except BaseException as exc:  # noqa: BLE001  (what the plugin raises is what the kit looks at)
            asked.error.append(exc)

    asked.thread = threading.Thread(target=run, daemon=True)
    asked.thread.start()
    return asked


def _pending(reg: Any, key: tuple[str, str, int]) -> bool:
    return bool(reg.get_pending(*key))


def answer(reg: Any, asked: Asked, choice: str, steering: str = "") -> None:
    """Answer *asked* as a person would, once it is pending under its own key."""
    end = time.monotonic() + 3.0
    while not _pending(reg, asked.key):
        assert asked.thread.is_alive(), f"request {asked.key} ended before anyone answered it"
        assert time.monotonic() < end, f"request {asked.key} never became pending under its own session, agent and id"
        time.sleep(0.005)
    reg.resolve(*asked.key, choice=choice, steering=steering)


def _answers_by_itself(plugin: Any) -> bool:
    """Whether the contract DECLARES that it answers with nobody to answer it (an unattended run): ``USES`` holds
    ``hitl.answer_by_itself``. What a run happened to produce never decides it: a contract that lost its registry
    and approves at once is not one that answers by itself, it is a broken one."""
    from mas.runtime.boundary.apis import declared_uses

    return "hitl.answer_by_itself" in declared_uses(type(plugin), "hitl_contract")


def _answers_at_once(plugin: Any) -> Any:
    """What a contract that declares it answers by itself answers, asked with nobody there: a mapping, at once."""
    asked = ask(plugin, timeout=1.0)
    asked.thread.join(2.0)
    assert not asked.thread.is_alive(), "the contract declares hitl.answer_by_itself and it waited"
    assert not asked.error, f"the contract declares hitl.answer_by_itself and it raised {asked.error[0]!r}"
    assert isinstance(asked.box[0], Mapping), f"it answered a {type(asked.box[0]).__name__}, not a mapping"
    return asked.box[0]


def _person(plugin: Any) -> Any:
    """The registry the kit answers through. A contract that does not declare it answers by itself waits for a person,
    and so offers the registry the person answers through."""
    reg = registry_of(plugin)
    assert reg is not None, (
        "the contract does not declare hitl.answer_by_itself, so it waits for a person, and it shows no registry "
        "(a _registry with get_pending and resolve) to answer through"
    )
    return reg


def _same_answer(got: Any, want: Any, question: str) -> None:
    assert isinstance(got, Mapping), f"it answered a {type(got).__name__}, not a mapping"
    assert got.get("choice") == want.get("choice") and (got.get("steering") or "") == (want.get("steering") or ""), (
        f"its answer changed with the request: {got.get('choice')!r}/{got.get('steering')!r}, "
        f"alone {want.get('choice')!r}/{want.get('steering')!r}"
    )
    if "question" in got:
        assert got["question"] == question, f"it answered the question {got['question']!r}, not {question!r}"


def _asked_and_answered(plugin: Any, reg: Any | None, choice: str, steering: str, **over: Any) -> Any:
    asked = ask(plugin, **over)
    if reg is not None:
        answer(reg, asked, choice, steering)
    return asked.result()


@invariant("HC-01", "It answers a mapping with a text choice (and text steering when it has any), for any question.")
def _shape(s: HitlContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    if reg is None and _answers_by_itself(p):
        _answers_at_once(p)
    for qtype in QUESTION_TYPES:
        for choices in ([], ["yes"], ["a", "b", "c"]):
            got = _asked_and_answered(p, reg, "yes", "", question_type=qtype, choices=choices, question=f"{qtype}? é密")
            assert isinstance(got, Mapping), f"{qtype}: it answered a {type(got).__name__}, not a mapping"
            assert isinstance(got.get("choice"), str), f"{qtype}: the choice is {got.get('choice')!r}, not text"
            assert isinstance(got.get("steering", ""), str), (
                f"{qtype}: the steering is {got.get('steering')!r}, not text"
            )


@invariant("HC-02", "What the person chose and said comes back unchanged.")
def _faithful(s: HitlContractSubject) -> None:
    p = s.make()
    reg = _person(p)
    for choice, steering in ANSWERS:
        got = _asked_and_answered(p, reg, choice, steering)
        assert got.get("choice") == choice, f"the person chose {choice[:40]!r} and it answered {got.get('choice')!r}"
        assert (got.get("steering") or "") == steering, "the steering of the person came back changed"


@invariant(
    "HC-03", "Nobody answering ends the request: with TimeoutError at the timeout, never with an approval, never never."
)
def _timeout(s: HitlContractSubject) -> None:
    p = s.make()
    asked = ask(p, timeout=0.2)
    asked.thread.join(4.0)
    assert not asked.thread.is_alive(), "no one answered and the request did not end at its timeout"
    if asked.error:
        assert isinstance(asked.error[0], TimeoutError), (
            f"no one answered and it raised {type(asked.error[0]).__name__}, not TimeoutError"
        )
        return
    raise AssertionError(f"no one answered and it returned {asked.box[0]!r} at the timeout instead of raising")


@invariant("HC-04", "A request that timed out is closed: nothing is left pending, and a late answer is refused.")
def _closed_after_timeout(s: HitlContractSubject) -> None:
    p = s.make()
    reg = _person(p)
    asked = ask(p, timeout=0.2)
    asked.thread.join(4.0)
    assert not asked.thread.is_alive() and asked.error, "the request did not end with an error at its timeout"
    assert not _pending(reg, asked.key), (
        "the request timed out and is still pending: a late answer would resume nothing"
    )
    try:
        reg.resolve(*asked.key, choice="yes")
    except KeyError:
        return
    raise AssertionError("a late answer to a request that timed out was accepted")


@invariant(
    "HC-05",
    "Each request gets its own answer: asked again under the same key, it is not answered with the earlier one.",
)
def _own_answer(s: HitlContractSubject) -> None:
    p = s.make()
    key = (f"kit-{uuid.uuid4().hex}", "agent-a", 7)
    reg = registry_of(p)
    if reg is None:
        # nobody answers: its answer is its own, so asked again under the same key it is the answer it gave first
        assert _answers_by_itself(p), (
            "the contract does not declare hitl.answer_by_itself, so it waits for a person, and it shows no registry "
            "(a _registry with get_pending and resolve) to answer through"
        )
        first = ask(p, key=key, question="first?").result()
        for question in ("second?", "third é?", "first?"):
            _same_answer(ask(p, key=key, question=question).result(), first, question)
        return
    for choice, steering in (("yes", "first"), ("no", "second"), ("maybe", "third"), ("yes", "")):
        got = _asked_and_answered(p, reg, choice, steering, key=key)
        assert got.get("choice") == choice and (got.get("steering") or "") == steering, (
            f"asked again with the same key, it answered {got.get('choice')!r}/{got.get('steering')!r} "
            f"for the person's {choice!r}/{steering!r}"
        )


@invariant("HC-06", "Requests asked at the same time do not mix: each gets the answer given to it, whatever the order.")
def _isolated(s: HitlContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    session = f"kit-{uuid.uuid4().hex}"
    if reg is None:
        # nobody answers: asked at the same time, each request gets the answer it gets alone, and its own question
        assert _answers_by_itself(p), (
            "the contract does not declare hitl.answer_by_itself, so it waits for a person, and it shows no registry "
            "(a _registry with get_pending and resolve) to answer through"
        )
        alone = ask(p, key=(session, "a", 0), question="alone?").result()
        crowd = [ask(p, key=(session, f"agent-{n % 2}", n), question=f"question {n}?") for n in range(8)]
        for n, a in enumerate(crowd):
            _same_answer(a.result(), alone, f"question {n}?")
        return
    keys = [(session, "a", 1), (session, "a", 2), (session, "b", 1), (f"{session}-other", "a", 1)]
    asked = [ask(p, key=k) for k in keys]
    for a in asked:
        end = time.monotonic() + 3.0
        while not _pending(reg, a.key):
            assert time.monotonic() < end, f"request {a.key} never became pending under its own session, agent and id"
            time.sleep(0.005)
    order = [3, 1, 0, 2]
    for n in order:
        reg.resolve(*keys[n], choice=f"choice-{n}", steering=f"steer-{n}")
    for n, a in enumerate(asked):
        got = a.result()
        assert got.get("choice") == f"choice-{n}" and (got.get("steering") or "") == f"steer-{n}", (
            f"request {keys[n]} was answered {got.get('choice')!r}, not the answer given to it"
        )


@invariant("HC-07", "It changes nothing it is given: the choices and the context stay as they were.")
def _no_mutation(s: HitlContractSubject) -> None:
    p = s.make()
    reg = registry_of(p)
    choices, context = ["yes", "no"], {"tool": "t", "nested": {"a": [1, 2]}}
    before = copy.deepcopy((choices, context))
    _asked_and_answered(p, reg, "yes", "", choices=choices, context_data=context)
    assert (choices, context) == before, "it changed the choices or the context it was given"


@invariant("HC-08", "An answered request is closed: a second answer to it is refused and the first stands.")
def _answered_once(s: HitlContractSubject) -> None:
    p = s.make()
    reg = _person(p)
    asked = ask(p)
    answer(reg, asked, "yes", "first")
    got = asked.result()
    try:
        reg.resolve(*asked.key, choice="no", steering="second")
    except KeyError:
        pass
    else:
        raise AssertionError("a second answer to an answered request was accepted")
    assert got.get("choice") == "yes" and (got.get("steering") or "") == "first", "the first answer did not stand"
    assert not _pending(reg, asked.key), "an answered request is still pending"


@invariant(
    "HC-09",
    "An answer to a request that was never asked is refused (KeyError) and leaves the open requests as they were: "
    "a key that differs from an open one by session, agent or id is not that request.",
)
def _unknown_id_error(s: HitlContractSubject) -> None:
    p = s.make()
    reg = _person(p)
    session = f"kit-{uuid.uuid4().hex}"
    asked = ask(p, key=(session, "agent-a", 5))
    end = time.monotonic() + 3.0
    while not _pending(reg, asked.key):
        assert time.monotonic() < end, "the request never became pending"
        time.sleep(0.005)
    strangers = [
        (session, "agent-a", 4),
        (session, "agent-a", 6),
        (session, "agent-a", 0),
        (session, "agent-b", 5),
        (session + "-x", "agent-a", 5),
        ("", "", 0),
        (f"kit-{uuid.uuid4().hex}", "agent-a", 5),
    ]
    for key in strangers:
        try:
            reg.resolve(*key, choice="yes", steering="intruder")
        except KeyError:
            pass
        else:
            raise AssertionError(f"an answer to {key}, never asked, was accepted")
        assert _pending(reg, asked.key), f"an answer to {key}, never asked, closed the request that was open"
        assert asked.thread.is_alive() and not asked.box, "an answer to a request never asked resumed another one"
    reg.resolve(*asked.key, choice="no", steering="mine")
    got = asked.result()
    assert got.get("choice") == "no" and (got.get("steering") or "") == "mine", "the request got a stranger's answer"


class _ToolAsksTheHuman:
    """A tool that asks, as ``request_human_input`` does: it raises the signal the wrapper turns into a request."""

    def __init__(self, signal: Any) -> None:
        self.signal = signal

    def execute(self, **kwargs: Any) -> Any:
        raise self.signal


@invariant(
    "HC-10",
    "What the person is shown is what the tool asked: through the real tool wrapper, the pending request holds the "
    "question, its type, the choices in their order and the context, and the answer comes back to the tool whole.",
)
def _choice_offered(s: HitlContractSubject) -> None:
    from types import SimpleNamespace

    from mas.library.standard.plugins.system_tools.wrappers import SystemToolHitlWrapper
    from mas.runtime.schema.hitl import HitlQuestionType
    from mas.runtime.system_tools.signal import RequestHitlSignal

    p = s.make()
    reg = registry_of(p)
    cases = [
        ("Proceed? é密", HitlQuestionType.CONFIRM, ["yes", "no"], {"tool": "t", "n": [1, 2]}),
        ("Which one?", HitlQuestionType.MULTIPLE_CHOICE, ["b", "a", "c", "a2"], {}),
        ("Say something", HitlQuestionType.FREE_FORM, [], {"hint": "é"}),
    ]
    for i, (question, qtype, choices, context) in enumerate(cases):
        session = f"kit-{uuid.uuid4().hex}"
        signal = RequestHitlSignal(
            question=question,
            question_type=qtype,
            choices=list(choices),
            context_data=copy.deepcopy(context),
            timeout=5.0,
        )
        wrapper = SystemToolHitlWrapper(_ToolAsksTheHuman(signal), hitl_contract=p)
        ctx = SimpleNamespace(session_id=session, agent_id="agent-a", correlation_id=10 + i)
        if reg is None:
            got = wrapper.on_execute_tool("request_human_input", {}, ctx=ctx, user="user-1")
            assert isinstance(got, Mapping) and isinstance(got.get("choice"), str), (
                f"the tool got {got!r} from a contract that answers by itself, not a mapping with a text choice"
            )
            assert isinstance(got.get("steering", ""), str), "the steering the tool got is not text"
            continue
        box: list[Any] = []
        errors: list[BaseException] = []

        def run(w: Any = wrapper, c: Any = ctx, b: list = box, e: list = errors) -> None:
            try:
                b.append(w.on_execute_tool("request_human_input", {}, ctx=c, user="user-1"))
            except BaseException as exc:  # noqa: BLE001
                e.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        key = (session, "agent-a", 10 + i)
        end = time.monotonic() + 3.0
        while not _pending(reg, key):
            assert thread.is_alive() and time.monotonic() < end, f"{question[:20]!r}: the request was never pending"
            time.sleep(0.005)
        (shown,) = reg.get_pending(*key)
        assert shown.question == question, f"the person was shown {shown.question!r}, the tool asked {question!r}"
        assert shown.question_type == qtype, f"the question type shown is {shown.question_type}, not {qtype}"
        assert list(shown.choices) == choices, f"the choices shown are {shown.choices}, the tool offered {choices}"
        assert dict(shown.context_data) == context, "the context shown is not the context the tool gave"
        pick = choices[-1] if choices else "free text é"
        reg.resolve(*key, choice=pick, steering="because")
        thread.join(5.0)
        assert not thread.is_alive() and not errors, f"the tool did not get the answer back: {errors[:1]}"
        assert box[0].get("choice") == pick and (box[0].get("steering") or "") == "because", (
            f"the tool got {box[0]!r} for the answer {pick!r}"
        )


@invariant(
    "HC-11",
    "An answer given while the asking call is held up (the agent is paused) is not lost: given after the request "
    "is open and before the call waits, it is delivered once when the call goes on.",
)
def _paused_answer_kept(s: HitlContractSubject) -> None:
    p = s.make()
    reg = _person(p)
    original = reg.register
    held = threading.Event()

    def register_then_stall(**kw: Any) -> Any:
        out = original(**kw)
        held.set()
        time.sleep(0.5)  # the caller is not scheduled: a pause between making the request visible and waiting
        return out

    reg.register = register_then_stall
    try:
        asked = ask(p, timeout=2.0)
        assert held.wait(3.0), "the request was never made visible"
        reg.resolve(*asked.key, choice="yes", steering="while paused")
        got = asked.result(4.0)
    except TimeoutError as exc:
        raise AssertionError("an answer given while the call was held up was lost and the request timed out") from exc
    finally:
        reg.register = original
    assert got.get("choice") == "yes" and (got.get("steering") or "") == "while paused", (
        f"the answer kept through the pause came back as {got!r}"
    )
    assert not _pending(reg, asked.key), "the request is still open after the answer was delivered"


@invariant(
    "HC-12",
    "A contract reaches a person, or answers with none, only through the host's hitl doors and only as it declared: "
    "an API it did not declare refuses with a typed error and one trace event and registers or answers nothing, and "
    "a contract that did not declare hitl.ask registers no question.",
)
def _hitl_doors(s: HitlContractSubject) -> None:
    from mas.runtime.boundary import host_doors
    from mas.runtime.boundary.apis import declared_uses
    from mas.runtime.boundary.hitl.registry import HitlResolverRegistry
    from mas.testkit.contracts.base import probe_undeclared
    from mas.testkit.contracts.host_door_probes import counted

    p = s.make()
    cls = type(p)
    reg = HitlResolverRegistry()
    doors, calls = counted(host_doors.DOORS, ("hitl.ask", "hitl.answer_by_itself"))
    args = {
        "hitl.ask": (
            (),
            {
                "question": "q",
                "session_id": "kit",
                "agent_id": "a",
                "correlation_id": 1,
                "question_type": "CONFIRM",
                "choices": [],
                "context_data": {},
                "timeout": 0.01,
                "registry": reg,
            },
        ),
        "hitl.answer_by_itself": ((), {"decision": "approve", "question": "q"}),
    }
    for declared_set in (declared_uses(cls, "hitl_contract"), frozenset()):
        bad = probe_undeclared(
            "hitl_contract", cls.__name__, declared_set, doors, args=args, probe=lambda: tuple(calls)
        )
        assert not bad, "; ".join(bad)
    if "hitl.ask" not in declared_uses(cls, "hitl_contract"):
        mine = registry_of(p)
        if mine is not None:
            registered: list[Any] = []
            original = mine.register
            mine.register = lambda **kw: (registered.append(kw), original(**kw))[1]
            try:
                asked = ask(p, timeout=0.2)
                asked.thread.join(1.0)
            finally:
                mine.register = original
            assert not registered, "the contract did not declare hitl.ask and still put a question to a person"


def declared(subject: HitlContractSubject) -> set[str]:
    """``person`` unless the contract declares ``hitl.answer_by_itself`` (an unattended run: nobody answers)."""
    return set() if _answers_by_itself(subject.make()) else {"person"}


def run_invariants(subject: HitlContractSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("hitl_contract", declared(subject)))


class HitlContractConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> HitlContractSubject:
        return HitlContractSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        rows = run_invariants(self._subject(), [inv_id])
        if not rows:
            pytest.skip("not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}"
