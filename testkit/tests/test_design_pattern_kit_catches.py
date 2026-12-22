#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The design pattern kit is mutation-tested: each deliberately broken pattern must turn its named invariant red.

``ReactPlugin`` is the real ReAct pattern; every mutant breaks one assumption of the contract. A pattern decides and
never touches the state, so a mutant that does (it writes a kernel field, schedules an egress, loses a steer) stands for
a defect of the kernel's side of the ask: it defines ``around_handle`` / ``around_steer``, which see the real ask and
what it takes, and the module wraps the kernel's asks to call them. It does so when it is imported, so that a child
process the kit starts (it imports the mutant by name) breaks the same way.
"""

from __future__ import annotations

import dataclasses
import time
import uuid

import mas.testkit.contracts.design_pattern as kit
import pytest
from kit_rows import one_row
from mas.library.standard.plugins.design_patterns.moderated_rounds import ModeratedRoundsPlugin
from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.library.standard.plugins.design_patterns.single_pass import SinglePassPlugin as SinglePass
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.kernel import pattern
from mas.runtime.kernel.ledger import step as ledger_step
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import DpState
from mas.runtime.registry import get_registry
from mas.runtime.schema.egress import EmitClientResponse, InvokeEngineIo, RequestCtxAssembly
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    HitlResolve,
    LifecycleAbort,
    LifecyclePause,
    UserInputReceived,
)
from mas.testkit.contracts import dp_model
from mas.testkit.contracts.design_pattern import (
    INVARIANTS,
    REGISTERED_FIRST_REPLY,
    DesignPatternConformance,
    run_invariants,
)
from mas.testkit.contracts.design_pattern import (
    SIMPLE_TABLE as _TABLE,
)
from mas.testkit.contracts.design_pattern_world import Subject
from mas.testkit.contracts.dp_model import MODELS
from mas.testkit.validate import main

SPEC = {"communication": {"peers": ["b", "c"]}}


def _tampering(ask: str):
    real = getattr(pattern, ask)

    def asked(plugin, *args):
        hook = getattr(plugin, f"around_{ask}", None)
        if hook is None:
            return real(plugin, *args)
        *front, config = args
        return hook(lambda *a, config: real(plugin, *a, config), *front, config=config)

    return asked


for _ask in ("handle", "steer"):
    if not getattr(getattr(pattern, _ask), "tampering", False):
        setattr(pattern, _ask, _tampering(_ask))
        getattr(pattern, _ask).tampering = True


def verdict(cls: type, inv_id: str, **kw) -> tuple[str, str]:
    target = f"{cls.__module__}:{cls.__qualname__}"
    rows = run_invariants(Subject(cls, "react", SPEC, target=target, **kw), [inv_id])
    row = one_row(rows)  # "outside" when the pattern does not declare the feature the check needs
    return row[2], row[3]


class NoId(ReactPlugin):
    plugin_id = ""


class BadModes(ReactPlugin):
    STEER_MODES = frozenset({"after", "sideways"})


class Raises(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, CtxAssemblyComplete):
            raise RuntimeError("boom")
        return handle(q, run, event, config=config)


class Pending(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        out = handle(q, run, event, config=config)
        if isinstance(event, UserInputReceived):
            q.scheduled_egress = "LLM_CALL"  # scheduled while the pattern is still building context
        return out


_counter = iter(range(10**6))


class Unrepeatable(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.dp_data["n"] = next(_counter)
        return handle(q, run, event, config=config)


class KeepsOnInstance(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            self.last_task = event.text
        return handle(q, run, event, config=config)


class NotJson(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.dp_data["seen"] = {1, 2}
        return handle(q, run, event, config=config)


class ForgetsOnRestore(ReactPlugin):
    """Needs what only the instance that took the user's input knows."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            self._task = event.text
        elif isinstance(event, EngineIoReturn) and not hasattr(self, "_task"):
            raise RuntimeError("lost the task")
        return handle(q, run, event, config=config)


class ReadsClock(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.dp_data["at"] = time.time()
        return handle(q, run, event, config=config)


class ReadsUuid(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.dp_data["run_id"] = str(uuid.uuid4())
        return handle(q, run, event, config=config)


class ArmsTimer(ReactPlugin):
    """React whose tool call is a timer: it arms ``deadline`` for 30 s."""

    ARMS_TIMERS = True
    timer = ("timer_set", {"id": "deadline", "after_s": 30})

    def around_handle(self, handle, q, run, event, *, config):
        out = handle(q, run, event, config=config)
        if q.pending_tool_name == "t":
            q.assign("pending_tool_name", self.timer[0])
            q.assign("pending_tool_args", dict(self.timer[1]))
        return out


class ArmsTimerItDeniesArming(ArmsTimer):
    """Declares it arms no timer, and a regression arms one."""

    ARMS_TIMERS = False


class DeclaresTimersAndArmsNone(ReactPlugin):
    """Declares it arms timers, and a regression stops arming them."""

    ARMS_TIMERS = True


class ArmsBadTimer(ArmsTimer):
    timer = ("timer_set", {"id": "", "after_s": -1})


class RaisesOnTimerMessage(ArmsTimer):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived) and event.text == "deadline":
            raise RuntimeError("nobody expected the timer")
        return super().around_handle(handle, q, run, event, config=config)


class TimerAware(ArmsTimer):
    """Remembers the timers it armed (in its state) and answers its own timer message without asking the model."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived) and event.sender == "a" and event.text in q.dp_data.get("armed", []):
            q.dp = DpState.IDLE
            return [EmitClientResponse(content="gave up waiting")]
        out = super().around_handle(handle, q, run, event, config=config)
        if q.pending_tool_name == "timer_set":
            q.dp_data["armed"] = sorted({*q.dp_data.get("armed", []), q.pending_tool_args["id"]})
        return out


class DropsTimersOfAnUnfinishedTurn(TimerAware):
    """A new turn finds the last one unanswered (the kernel ended it) and cleans up: it forgets its timers."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            if q.dp_data.get("open"):
                q.dp_data["armed"] = []
            q.dp_data["open"] = True
        out = super().around_handle(handle, q, run, event, config=config)
        if any(isinstance(e, EmitClientResponse) for e in out):
            q.dp_data["open"] = False
        return out


class ExpiresByClock(ReactPlugin):
    """Gives up on a turn that lasts more than ten minutes by its injected clock, a pause included."""

    def _clock(self) -> float:
        return 0.0

    def around_handle(self, handle, q, run, event, *, config):
        now = self._clock()
        if isinstance(event, UserInputReceived):
            q.dp_data["t0"] = now
        elif isinstance(event, EngineIoReturn) and now - q.dp_data.get("t0", now) > 600:
            q.dp = DpState.IDLE
            return [EmitClientResponse(content="took too long")]
        return handle(q, run, event, config=config)


class SteerDropsOpenTurn(ReactPlugin):
    """A steer that lands on a turn in progress is lost (the preempt mode)."""

    def around_steer(self, steer, ctx, event, *, config):
        return steer(ctx, event, config=config) if ctx.dp == DpState.IDLE else DpState.IDLE


class SteerFromIdleIgnored(ReactPlugin):
    """A steer from idle starts nothing (the after mode)."""

    def around_steer(self, steer, ctx, event, *, config):
        return DpState.IDLE if ctx.dp == DpState.IDLE else steer(ctx, event, config=config)


class WaitsForTheDroppedTurn(ReactPlugin):
    """Believes a turn is still open until it has answered it: a replaced turn blocks the one that replaces it."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            if q.dp_data.get("open"):
                return []
            q.dp_data["open"] = True
        out = handle(q, run, event, config=config)
        if any(isinstance(e, EmitClientResponse) for e in out):
            q.dp_data["open"] = False
        return out


class BoundedReact(ReactPlugin):
    """React that answers instead of asking for a third round."""

    LIMIT = 3

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            q.dp_data["rounds"] = 0
        elif (
            isinstance(event, EngineIoReturn)
            and event.response_kind == "MODEL_TEXT"
            and any(w.correlation_id == event.correlation_id for w in q.outbound_waits)
        ):
            q.dp_data["rounds"] = q.dp_data.get("rounds", 0) + 1
            if q.dp_data["rounds"] >= self.LIMIT and event.next_step == "TOOL_CALL":
                event = event.model_copy(update={"next_step": "STOP", "text": "round limit"})
        return handle(q, run, event, config=config)

    def around_steer(self, steer, ctx, event, *, config):
        ctx.dp_data["rounds"] = 0  # a steer starts the rounds again, as a user input does
        return steer(ctx, event, config=config)


class ForgetsToCountAgainOnSteer(BoundedReact):
    def around_steer(self, steer, ctx, event, *, config):
        return steer(ctx, event, config=config)


class OneRoundTooMany(BoundedReact):
    LIMIT = 4


class MintsIds(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        out = handle(q, run, event, config=config)
        return [
            e.model_copy(update={"correlation_id": e.correlation_id + 5000}) if isinstance(e, InvokeEngineIo) else e
            for e in out
        ]


class CallsAnEngine(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            coro = SimulatedEngine().ainvoke(InvokeEngineIo(correlation_id=1, op="LLM_CALL"))
            try:
                coro.send(None)
            except StopIteration:
                pass
        return handle(q, run, event, config=config)


class RefusesUnknownParams(ReactPlugin):
    def validate_params(self, config):
        params = (config.agent_spec.get("design_pattern") or {}).get("params")
        if params:
            raise ValueError(f"unknown params {sorted(params)}")


class AcceptsAnyParams(ReactPlugin):
    def validate_params(self, config):
        return None


class WritesKernelField(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.peers = q.peers._replace(gov_state="IDLE")
        return handle(q, run, event, config=config)


class SkipsGovernance(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        out = handle(q, run, event, config=config)
        if isinstance(event, CtxAssemblyComplete):
            out = [*out, InvokeEngineIo(correlation_id=run.allocate_correlation_id(), op="TOOL_CALL")]
        return out


class RemembersTurnOne(ReactPlugin):
    """From the second turn on it answers without asking the model."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, UserInputReceived):
            seen = q.dp_data.get("seen", 0)
            q.dp_data["seen"] = seen + 1
            if seen:
                q.dp = DpState.IDLE
                return [EmitClientResponse(content="same as before")]
        return handle(q, run, event, config=config)


class AnswersStaleReturns(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, EngineIoReturn) and q.dp == DpState.IDLE:
            return [RequestCtxAssembly(collect_id="again")]
        return handle(q, run, event, config=config)


class RaisesOutOfOrder(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, CtxAssemblyComplete) and q.dp == DpState.IDLE:
            raise RuntimeError("unexpected")
        return handle(q, run, event, config=config)


class Hangs(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, CtxAssemblyComplete):
            while True:
                pass
        return handle(q, run, event, config=config)


class RaisesOnEmptyReply(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, EngineIoReturn) and event.response_kind == "MODEL_TEXT" and event.text == "":
            raise ValueError("empty reply")
        return handle(q, run, event, config=config)


_LOG: list[str] = []


class SharesAcrossInstances(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        _LOG.append(type(event).__name__)
        return handle(q, run, event, config=config)


class HashOrder(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        q.dp_data["order"] = ",".join({"alpha", "beta", "gamma", "delta", "epsilon"})
        return handle(q, run, event, config=config)


class StaysEvaluating(ReactPlugin):
    def around_handle(self, handle, q, run, event, *, config):
        out = handle(q, run, event, config=config)
        if isinstance(event, UserInputReceived):
            q.dp = DpState.EVALUATING
        return out


class RaisesOnJunkParams(ReactPlugin):
    def validate_params(self, config):
        return None  # accepts them at configuration, and raises in the turn

    def around_handle(self, handle, q, run, event, *, config):
        params = (config.agent_spec.get("design_pattern") or {}).get("params")
        if isinstance(params, dict) and "__junk__" in params:
            raise ValueError("unknown params")
        return handle(q, run, event, config=config)


class LaxConfirm(ModeratedRoundsPlugin):
    """Counts any reply of a confirmer as a confirmation: the schema of the reply is not enforced."""

    def definition(self, config, participants):
        table = super().definition(config, participants)
        confirm = table["states"]["confirm"]
        # the unreadable-reply row is dropped: a reply that is neither confirm nor reject falls through to commit
        confirm["on"] = [row for row in confirm["on"] if row.get("when") != {"out.ok": False}]
        confirm["on"].insert(0, {"set": {"status": "committed", "final_plan": "{plan}"}, "goto": "done"})
        return table


MUTANTS = [
    ("DP-01", NoId, "plugin_id"),
    ("DP-01", BadModes, "STEER_MODES"),
    ("DP-02", Raises, "raised"),
    ("DP-03", Pending, "scheduled egress"),
    ("DP-04", Unrepeatable, ""),
    ("DP-05", KeepsOnInstance, "per-turn state"),
    ("DP-06", NotJson, ""),
    ("DP-07", ForgetsOnRestore, "restored"),
    ("DP-08", ReadsClock, "time.time"),
    ("DP-08", ReadsUuid, "uuid.uuid4"),
    ("DP-09", WritesKernelField, "peers"),
    ("DP-10", SkipsGovernance, "without the chain"),
    ("DP-11", RemembersTurnOne, "turn two"),
    ("DP-12", AnswersStaleReturns, "unknown id"),
    ("DP-13", RaisesOutOfOrder, "raise"),
    ("DP-15", Hangs, "loops without calling the engine"),
    ("DP-16", RaisesOnEmptyReply, "raised"),
    ("DP-17", ForgetsOnRestore, "restore after step"),
    ("DP-18", AnswersStaleReturns, "replayed return"),
    ("DP-19", SharesAcrossInstances, "_LOG"),
    ("DP-20", HashOrder, "hash seeds"),
    ("DP-21", SkipsGovernance, "no wait"),
    ("DP-22", StaysEvaluating, "EVALUATING"),
    ("DP-24", RaisesOnJunkParams, "__junk__"),
    ("DP-25", ArmsBadTimer, "timer_set"),
    ("DP-26", RaisesOnTimerMessage, "raised"),
    ("DP-27", ExpiresByClock, "not the uninterrupted one"),
    ("DP-28", SteerDropsOpenTurn, "preempt"),
    ("DP-28", SteerFromIdleIgnored, "after"),
    ("DP-28", WaitsForTheDroppedTurn, "replace"),
    ("DP-29", DropsTimersOfAnUnfinishedTurn, "the timer message"),
    ("DP-31", MintsIds, "never allocated"),
    ("DP-31", CallsAnEngine, "called an engine itself"),
    ("DP-32", LaxConfirm, "out of schema or out of phase was applied"),
]

# Mutants that need the hook that makes their invariant apply.
HOOKED = [
    ("DP-30", OneRoundTooMany, {"max_rounds": 3}, "its bound is 3"),
    ("DP-28", ForgetsToCountAgainOnSteer, {"max_rounds": 3}, "after: a steer from idle asked"),
    ("DP-30", ReactPlugin, {"max_rounds": 3}, "no bound of its own"),
]


@pytest.mark.parametrize(
    ("inv_id", "mutant", "hook", "reason"), HOOKED, ids=[f"{i}-{m.__name__}" for i, m, _, _ in HOOKED]
)
def test_each_hooked_mutant_turns_its_invariant_red(inv_id: str, mutant: type, hook: dict, reason: str) -> None:
    got, detail = verdict(mutant, inv_id, **hook)
    assert got == "fail", detail
    assert reason in detail


@pytest.mark.parametrize(("inv_id", "mutant", "reason"), MUTANTS, ids=[f"{i}-{m.__name__}" for i, m, _ in MUTANTS])
def test_each_mutant_turns_its_invariant_red(
    inv_id: str, mutant: type, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kit, "WATCHDOG", 2)
    got, detail = verdict(mutant, inv_id)
    assert got == "fail", detail
    assert reason in detail


# Mutants of the kernel itself: DP-33 to DP-35 check what the kernel keeps for every pattern, so the broken part is the
# kernel (patched for the test), not the pattern.


def _around_transition(monkeypatch: pytest.MonkeyPatch, before=None, after=None) -> None:
    real = RuntimeKernel.transition

    def transition(self, event):
        if before:
            before(self, event)
        result = real(self, event)
        if after:
            after(self, event, result)
        return result

    monkeypatch.setattr(RuntimeKernel, "transition", transition)


def _interrupted(kernel):
    return [r for r in kernel.run.events if r.placeholder and r.response_kind == "ERROR"]


def _set_rows(kernel, rows) -> None:
    """Put other rows in the ledger (a mutant's way: the kernel itself never edits a row)."""
    state = kernel.run.state
    kernel.run.state, _ = ledger_step(
        state, "restore", rows=tuple(rows), allocated_high=state.allocated_high, next_seq=state.next_seq
    )


def _unanswered_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    def after(kernel, event, _result):  # the interrupted calls get no answer
        if isinstance(event, (LifecycleAbort, LifecyclePause)):
            _set_rows(kernel, [r for r in kernel.run.events if r not in _interrupted(kernel)])

    _around_transition(monkeypatch, after=after)


def _answered_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    def after(kernel, event, _result):  # an abort writes the answers of the calls again
        if isinstance(event, LifecycleAbort):
            _set_rows(
                kernel, [*kernel.run.events, *(dataclasses.replace(r, seq=r.seq + 1000) for r in _interrupted(kernel))]
            )

    _around_transition(monkeypatch, after=after)


def _unknown_answer_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def before(kernel, event):  # an answer nobody asked for is taken as a refusal
        if isinstance(event, HitlResolve) and event.request_id not in kernel.q.hitl_holds:
            kernel.q.assign("hitl_block_committed", True)

    _around_transition(monkeypatch, before=before)


def _deferred(monkeypatch: pytest.MonkeyPatch, keep) -> None:
    from mas.runtime.kernel import control
    from mas.runtime.kernel.hitl_step import as_resolve
    from mas.runtime.kernel.orchestrator import _Control

    def defer(carrier):  # the step ``defer_answer`` of the row ``route``
        answer = as_resolve(carrier.q, carrier.event)
        hold = carrier.q.hitl_holds.get(answer.request_id)
        if hold is not None and keep(hold, answer):
            carrier.q.apply("holds", "defer", request_id=answer.request_id, answer=answer.model_dump(mode="json"))

    control.events()  # the table is compiled (it puts its steps on the carriers) before a step is replaced
    monkeypatch.setitem(_Control.steps, "defer_answer", defer)


KERNEL_MUTANTS = [
    ("DP-33", _unanswered_abort, "have no result row"),
    ("DP-33", _answered_twice, "answered twice"),
    ("DP-34", _unknown_answer_blocks, "changed the state"),
    ("DP-35", lambda mp: _deferred(mp, lambda hold, _a: True), "keeps the second answer"),  # the last answer wins
    ("DP-35", lambda mp: _deferred(mp, lambda hold, _a: not hold.deferred), "keeps the first answer"),  # the first
]


@pytest.mark.parametrize(
    ("inv_id", "patch", "reason"), KERNEL_MUTANTS, ids=[f"{i}-{n}" for n, (i, _, _) in enumerate(KERNEL_MUTANTS)]
)
def test_each_kernel_mutant_turns_its_invariant_red(
    inv_id: str, patch, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch(monkeypatch)
    got, detail = verdict(ReactPlugin, inv_id)
    assert got == "fail", detail
    assert reason in detail


def test_a_pattern_that_calls_no_tool_is_not_checked_for_what_the_kernel_keeps() -> None:
    for inv_id in ("DP-33", "DP-34", "DP-35"):
        assert verdict(SinglePass, inv_id)[0] == "outside"


def test_every_invariant_has_a_mutant() -> None:
    covered = {i for i, _, _ in MUTANTS} | {i for i, _, _, _ in HOOKED} | {i for i, _, _ in KERNEL_MUTANTS}
    # DP-36 (a pattern asks only for what it declared) is mutation-tested in test_api_gate_model_tools_steer_catches.py
    assert covered | {"DP-14", "DP-23", "DP-36"} == set(INVARIANTS)


def test_the_wrong_reference_schedule_turns_the_schedule_check_red() -> None:
    assert verdict(ReactPlugin, "DP-23", model="react")[0] == "ok"
    got, detail = verdict(ReactPlugin, "DP-23", model="single_pass")
    assert got == "fail"
    assert "single_pass asked" in detail
    assert verdict(ReactPlugin, "DP-23")[0] == "ok"  # it declares the react schedule itself (TRACE_MODEL)
    assert verdict(NoSchedule, "DP-23")[0] == "outside"


def test_a_pattern_that_arms_a_timer_passes_the_timer_checks() -> None:
    assert verdict(ArmsTimer, "DP-25")[0] == "ok"
    assert verdict(ArmsTimer, "DP-26")[0] == "ok"
    assert verdict(ReactPlugin, "DP-25")[0] == "ok"  # it declares no timer (the default), and asks for none
    assert verdict(ReactPlugin, "DP-26")[0] == "outside"


def test_a_pattern_whose_timer_arming_does_not_match_its_declaration_is_caught() -> None:
    assert verdict(ArmsTimerItDeniesArming, "DP-25")[0] == "fail"
    for inv_id in ("DP-25", "DP-26", "DP-29"):
        assert verdict(DeclaresTimersAndArmsNone, inv_id)[0] in ("fail", "error"), inv_id


def test_a_pattern_whose_run_spans_turns_may_ask_differently_in_turn_two() -> None:
    class Spans(RemembersTurnOne):
        RUN_SPANS_TURNS = True

    assert verdict(RemembersTurnOne, "DP-11")[0] == "fail"
    assert verdict(Spans, "DP-11")[0] == "ok"


class NoSchedule(ReactPlugin):
    """Follows no reference schedule."""

    TRACE_MODEL = None


class NoSteerMode(ReactPlugin):
    """Declares no steer mode."""

    STEER_MODES = frozenset()


class DeclaresToolCallsAndSendsNone(SinglePass):
    """Declares it asks for tool calls, and makes one model call and answers."""

    SENDS_TOOL_CALLS = True


def test_a_pattern_that_declares_no_steer_mode_is_outside_the_steer_check() -> None:
    assert verdict(NoSteerMode, "DP-28")[0] == "outside"
    assert verdict(ReactPlugin, "DP-28")[0] == "ok"


@pytest.mark.parametrize("inv_id", ["DP-33", "DP-34", "DP-35"])
def test_a_pattern_that_declares_tool_calls_and_sends_none_fails(inv_id: str) -> None:
    assert verdict(DeclaresToolCallsAndSendsNone, inv_id)[0] == "fail"


class NeedsJson(ReactPlugin):
    """Raises unless the model's last word is a JSON object."""

    def around_handle(self, handle, q, run, event, *, config):
        if isinstance(event, EngineIoReturn) and event.response_kind == "MODEL_TEXT" and event.next_step == "STOP":
            assert event.text.startswith("{"), "the model did not answer in JSON"
        return handle(q, run, event, config=config)


def test_the_simulated_model_answers_what_the_pattern_asks_for() -> None:
    assert verdict(NeedsJson, "DP-02")[0] == "fail"
    got = run_invariants(Subject(NeedsJson, "react", SPEC, reply='{"ok": 1}'), only=["DP-02"])
    assert got[0][2] == "ok"


def test_params_that_are_accepted_turn_the_params_check_red() -> None:
    assert verdict(AcceptsAnyParams, "DP-14", bad_params=[{"nonsense": 1}])[0] == "fail"
    assert verdict(RefusesUnknownParams, "DP-14", bad_params=[{"nonsense": 1}])[0] == "ok"


def test_the_params_check_probes_an_unknown_param_when_no_bad_params_are_given() -> None:
    assert verdict(RefusesUnknownParams, "DP-14")[0] == "ok"
    got, detail = verdict(AcceptsAnyParams, "DP-14")
    assert (got, "__unknown_param__" in detail) == ("fail", True)


def test_a_pattern_that_remembers_its_timer_and_bounds_its_rounds_passes_everything() -> None:
    for cls, hook in ((TimerAware, {}), (BoundedReact, {"max_rounds": 3})):
        report = run_invariants(Subject(cls, "react", SPEC, target=f"{cls.__module__}:{cls.__qualname__}", **hook))
        # DP-09 reads the module, and this one holds the mutants that write kernel fields
        assert [r for r in report if r[2] not in ("ok", "skip") and r[0] not in KERNEL_DEFECTS | {"DP-09"}] == [], cls
    assert verdict(TimerAware, "DP-29")[0] == "ok"
    assert verdict(BoundedReact, "DP-30", max_rounds=3)[0] == "ok"
    assert verdict(ReactPlugin, "DP-29")[0] == "outside"
    assert verdict(ReactPlugin, "DP-30")[0] == "outside"


# The kernel breaks none of the invariants any more.
KERNEL_DEFECTS: set[str] = set()


def test_the_unmutated_pattern_passes_everything() -> None:
    assert [r for r in run_invariants(Subject(ReactPlugin, "react", SPEC)) if r[2] != "ok"] == []


class TestReactConformance(DesignPatternConformance):
    pattern_class = ReactPlugin
    pattern_name = "react"


def test_the_command_line_reports_and_exits(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["design_pattern", "react", "--only", "DP-01"]) == 0
    assert "holds" in capsys.readouterr().out
    assert main(["design_pattern", "react", "--only", "DP-01", "--details"]) == 0
    assert "PASS  DP-01" in capsys.readouterr().out
    assert main(["design_pattern", f"{__name__}:BadModes", "--only", "DP-01", "--json"]) == 1
    assert '"verdict": "fail"' in capsys.readouterr().out


# State tables that compose: a child pattern, a nested state machine, parallel regions, and a signal.
_REGION = {
    "start": "r",
    "states": {
        "r": {"run": "delegate", "agents": ["b"], "input": "go", "on": [{"goto": "e"}]},
        "e": {"run": "end", "result": "ok"},
    },
}
_COMPOSED = {
    "nested-pattern": {
        "start": "a",
        "states": {
            "a": {"run": "pattern", "pattern": "react", "agents": ["b"], "input": "go", "on": [{"goto": "z"}]},
            "z": {"run": "end", "result": "ok"},
        },
    },
    "nested-machine": {
        "start": "a",
        "states": {
            "a": {
                "run": "pattern",
                "pattern": "state_machine",
                "params": _TABLE,
                "agents": ["b"],
                "input": "go",
                "on": [{"goto": "z"}],
            },
            "z": {"run": "end", "result": "ok"},
        },
    },
    "regions": {
        "start": "a",
        "states": {
            "a": {"run": "parallel", "regions": {"one": _REGION, "two": _REGION}, "join": "all", "on": [{"goto": "z"}]},
            "z": {"run": "end", "result": "ok"},
        },
    },
    "signals": {
        **_TABLE,
        "signals": [{"when": {"elapsed": {"gt": 100000}}, "goto": "z"}],
    },
}


def _composed() -> list[tuple[str, type, dict]]:
    cls = get_registry().resolve_by_type("design_pattern", "state_machine").load_class()
    return [
        (
            f"state_machine:{label}",
            cls,
            {"communication": {"peers": ["b", "c"]}, "design_pattern": {"type": "state_machine", "params": table}},
        )
        for label, table in _COMPOSED.items()
    ]


_ALL = _composed()  # certify-all runs every registered pattern with its own spec; these are the compositions


@pytest.mark.parametrize(("name", "cls", "spec"), _ALL, ids=[n for n, _, _ in _ALL])
def test_a_composed_state_machine_passes(name: str, cls: type, spec: dict) -> None:
    name = name.split(":")[0]
    target = f"{cls.__module__}:{cls.__qualname__}"
    first = REGISTERED_FIRST_REPLY.get(name)
    report = run_invariants(
        Subject(cls, name, spec, target=target, model=name if name in MODELS else None, first_reply=first)
    )
    assert [(i, d) for i, _, v, d in report if v != "ok"] == []


def test_the_trace_option_writes_every_scenario_as_json(tmp_path) -> None:
    import json

    assert main(["design_pattern", "react", "--only", "DP-01", "--trace", str(tmp_path)]) == 0
    files = sorted(p.name for p in tmp_path.glob("*.json"))
    assert "react.plain.json" in files and "react.fuzz-1.json" in files
    run = json.loads((tmp_path / "react.plain.json").read_text())
    assert run["model"] == "react" and run["config"]["max_cot_pass"] == 1
    first = run["steps"][0]
    assert (first["kind"], first["dp_before"], first["expect_dp"]) == ("UserInputReceived", "IDLE", "CTX_BUILD")


def test_the_scheduler_model_refuses_what_the_scheduler_does_not_do() -> None:
    from types import SimpleNamespace

    from mas.runtime.kernel.state import DpState

    def step(kind: str, before: DpState, after: DpState):
        return SimpleNamespace(event=type(kind, (), {})(), before=before, after=after)

    ok = step("UserInputReceived", DpState.IDLE, DpState.CTX_BUILD)
    assert dp_model.step_problem(ok) == ""
    assert "CTX_BUILD" in dp_model.step_problem(step("EngineIoReturn", DpState.AWAITING_INGRESS, DpState.CTX_BUILD))
    assert "crossed inside a step" in dp_model.step_problem(
        step("EngineIoReturn", DpState.AWAITING_INGRESS, DpState.EVALUATING)
    )
    assert dp_model.reaches("AWAITING_INGRESS", "IDLE")
