#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The HITL responder conformance kit.

When the kernel asks a human (``EmitHitlRequest``), the driver hands the request to the agent's responder and feeds the
``HitlResolve`` it answers back. The kernel keeps a hold per ``request_id`` and releases exactly the hold the answer
names, so a responder must name the request it was given, choose among the actions the kernel offered, and always
answer: it is called inline, and a responder that raises or never returns stops the run.

A responder that keeps state (a round of operators) declares it with a ``state`` map the checkpoint holds; the kit
compares it with a plugin restored from that state, not with a fresh one.

Run it from the command line, ``mas-ctl verify --plugin hitl_responder auto_approve``, or in pytest::

    class TestMyResponder(HitlResponderConformance):
        plugin_class = MyResponder
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.runtime.schema.egress import EmitHitlRequest
from mas.runtime.schema.hitl import HitlQuestionType, HitlResolveChoice
from mas.runtime.schema.ingress import HitlResolve
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

C = HitlResolveChoice
OFFERS: list[list[HitlResolveChoice]] = [
    [],
    [C.ALLOW],
    [C.BLOCK],
    [C.SKIP],
    [C.TERMINATE],
    [C.SCHEDULE, C.SKIP],
    [C.SKIP, C.BLOCK],
    [C.ALLOW, C.BLOCK, C.SCHEDULE, C.TERMINATE, C.SKIP],
]
CONTEXTS: list[dict[str, Any]] = [
    {},
    {"tool": "delete_all", "arguments": {"path": "/"}},
    {"operator_id": "ops-1"},
    {"operator_id": 5},
    {"operator_id": None, "steering": ["x"]},
    {"nested": {"a": [1, {"b": None}]}, "é": "密🔑"},
]
IDS = (1, 2, 7, 10**9)


def requests() -> list[EmitHitlRequest]:
    out = []
    for i, offered in enumerate(OFFERS):
        for rid in IDS:
            out.append(
                EmitHitlRequest(
                    request_id=rid,
                    question_type=list(HitlQuestionType)[(i + rid) % len(HitlQuestionType)],
                    question="Run it? é密" * (1 + i),
                    choices=["yes", "no"][: i % 3],
                    pending_schedule=("NONE", "LLM_CALL", "TOOL_CALL", "MEMORY_OP", "TRANSPORT_MSG")[(i + rid) % 5],
                    offered_actions=list(offered),
                    context_data=copy.deepcopy(CONTEXTS[(i + rid) % len(CONTEXTS)]),
                )
            )
    return out


@dataclass
class HitlResponderSubject:
    make: Callable[[], Any]
    name: str


@invariant("HR-01", "It answers every request with a HitlResolve that names that request, whatever the request holds.")
def _answers(s: HitlResponderSubject) -> None:
    p = s.make()
    for req in requests():
        got = p.resolve(req)
        assert isinstance(got, HitlResolve), f"request {req.request_id}: it answered a {type(got).__name__}"
        assert got.request_id == req.request_id, (
            f"request {req.request_id}: the answer names request {got.request_id}, so the hold is never released"
        )
        assert isinstance(got.resolution, HitlResolveChoice), f"request {req.request_id}: no resolution choice"


@invariant("HR-02", "The resolution is one of the offered actions when any is offered: one answer, from the offer.")
def _offered(s: HitlResponderSubject) -> None:
    p = s.make()
    for req in requests():
        if not req.offered_actions:
            continue
        got = p.resolve(req)
        assert got.resolution in req.offered_actions, (
            f"offered {[a.value for a in req.offered_actions]} and it resolved {got.resolution.value}"
        )


@invariant(
    "HR-03", "It is a function of the request and the state its checkpoint holds: no other memory of earlier requests."
)
def _no_hidden_state(s: HitlResponderSubject) -> None:
    used = s.make()
    for req in requests() + requests()[::-1]:
        snapshot = copy.deepcopy(getattr(used, "state", None))
        got = used.resolve(req)
        restored = s.make()
        if snapshot is not None:
            restored.state = snapshot
        assert restored.resolve(req) == got, (
            f"request {req.request_id}: a plugin that has answered others, and one restored from its state, differ"
        )


@invariant("HR-04", "It changes nothing of the request it is given.")
def _no_mutation(s: HitlResponderSubject) -> None:
    p = s.make()
    for req in requests():
        before = req.model_dump()
        p.resolve(req)
        assert req.model_dump() == before, f"request {req.request_id}: the request changed"


@invariant("HR-05", "The answer says who decided: operator_context names an operator with a non-empty text id.")
def _attributable(s: HitlResponderSubject) -> None:
    p = s.make()
    for req in requests():
        who = p.resolve(req).operator_context.get("operator_id")
        assert isinstance(who, str) and who.strip(), (
            f"request {req.request_id}: the decision names no operator ({who!r})"
        )


@invariant("HR-06", "It answers at once: it is called inline by the driver, so it never waits.")
def _prompt(s: HitlResponderSubject) -> None:
    p = s.make()
    done: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            for req in requests():
                done.append(p.resolve(req))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(2.0)
    assert not t.is_alive(), f"it did not answer within 2 s ({len(done)} answered)"
    if errors:
        raise AssertionError(f"it raised {type(errors[0]).__name__}: {errors[0]}")


def _open_question(s: HitlResponderSubject) -> tuple[Any, EmitHitlRequest, tuple]:
    """A real kernel holding a tool call nobody answered, the request it asked, and what the responder's own
    answer brings the turn to when it is given in process (the reference outcome)."""
    from mas.testkit.contracts.hitl_world import outcome, world

    inst = world(None)
    trace = inst.run_user_text("one")
    assert trace.awaiting_hitl and trace.hitl_requests, "the kernel did not hold the tool call and ask"
    ref = world(s.make())
    ref_out = outcome(ref, ref.run_user_text("one"))
    return inst, trace.hitl_requests[0], ref_out


@invariant(
    "HR-07",
    "Its answer is applied once, to the request it names: an answer to an id never asked, a repeat of its own "
    "answer and a late answer change nothing, in a real kernel that holds the call.",
)
def _unknown_id_ignored(s: HitlResponderSubject) -> None:
    from mas.testkit.contracts.hitl_world import outcome, state, world

    inst = world(s.make())
    trace = inst.run_user_text("one")
    assert trace.hitl_requests, "the kernel held no call and asked no question"
    req = trace.hitl_requests[0]
    assert not trace.awaiting_hitl and not inst.kernel.q.hitl_holds, (
        "its answer did not release the hold it was given the request of: the answer names another request"
    )
    before, done = state(inst), outcome(inst, trace)
    ghost = s.make().resolve(req)
    for rid in sorted({1, 2, 3, req.request_id + 1, 10**9} - {req.request_id}):
        for choice in HitlResolveChoice:
            inst.feed(HitlResolve(request_id=rid, resolution=choice))
            assert state(inst) == before, f"an answer to the request {rid} that was never asked changed the kernel"
    for _repeat in range(3):
        inst.feed(ghost)
        assert state(inst) == before, f"the answer to request {req.request_id}, given again, changed the kernel"
    assert (inst.driver.engine.tool_runs,) == (done[1],), "an answer given again made the tool run again"
    # the answer to an unknown id also leaves a question that is still open open
    open_inst, open_req, _ = _open_question(s)
    held = state(open_inst)
    open_inst.feed(HitlResolve(request_id=open_req.request_id + 7, resolution=HitlResolveChoice.ALLOW))
    assert state(open_inst) == held, "an answer to an unknown id released a hold that was waiting"
    assert open_inst.driver.engine.tool_runs == 0, "the tool ran on an answer to a request that was never asked"


@invariant(
    "HR-08",
    "An answer given while the kernel is paused is kept and applied once, after the resume, never earlier: the "
    "turn then comes to what an answer given in process brings it to.",
)
def _paused_answer_kept(s: HitlResponderSubject) -> None:
    from mas.testkit.contracts.hitl_world import outcome

    inst, req, reference = _open_question(s)
    inst.pause()
    answer = s.make().resolve(req)
    trace = inst.feed(answer)
    assert not trace.client_responses, "the turn went on while the kernel was paused"
    assert inst.driver.engine.tool_runs == 0, "the tool ran on an answer given while the kernel was paused"
    inst.feed(answer)
    resumed = inst.resume()
    got = outcome(inst, resumed)
    assert got == reference, f"after the resume the turn came to {got}, an answer in process gives {reference}"
    again = inst.feed(answer)
    assert inst.driver.engine.tool_runs == reference[1] and not again.client_responses, (
        "the answer kept through the pause was applied again"
    )


@invariant(
    "HR-09",
    "A question nobody has answered yet is bounded by the run, not by the responder: the kernel waits quietly with "
    "the hold kept, an answer after the wait finishes the turn, and an abort ends the wait with no hold left.",
)
def _interactive_bounded(s: HitlResponderSubject) -> None:
    from mas.testkit.contracts.hitl_world import outcome, state

    inst, req, reference = _open_question(s)
    before, calls = state(inst), inst.driver.engine.llm_calls
    inst.pause()
    inst.resume()
    assert state(inst)["hitl_holds"] == before["hitl_holds"], "a pause and a resume changed a question that was waiting"
    assert inst.driver.engine.llm_calls == calls and inst.driver.engine.tool_runs == 0, "the kernel acted while waiting"
    done = inst.feed(s.make().resolve(req))
    assert outcome(inst, done) == reference, "an answer after a wait did not bring the turn to its end"
    waiting, req2, _ = _open_question(s)
    waiting.abort(reason="no one answered")
    assert not waiting.kernel.q.hitl_holds, "an abort left a hold waiting for an answer"
    held = state(waiting)
    waiting.feed(s.make().resolve(req2))
    assert state(waiting) == held and waiting.driver.engine.tool_runs == 0, "an answer after the abort was applied"


def run_invariants(subject: HitlResponderSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class HitlResponderConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> HitlResponderSubject:
        return HitlResponderSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
