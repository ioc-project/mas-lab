#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Two properties of the kernel that a mutation of the code breaks, not only a review:

1. EVERY FIRED ROW IS OBSERVED. Each row of ``kernel.yaml`` that fires is exactly one ``machine_step`` event of the
   machine ``kernel``, in the order the rows fired, with the row's name and the facts it was chosen by. The test
   counts the rows fired by its own means (it reads the lookups of the one place that fires them) and compares.
2. EVERY CALL IS JUDGED. No tool call, model call, memory or transport call is sent without governance having
   answered that call (allow, log or modify) before it, and no result enters the ledger without the ingress chain
   having judged it: through a plain call, a batch, a retry, a human's answer and a resume.

Each property has mutants: the code is changed (an emission dropped or doubled, a judgement skipped) and the checker
must fail. A checker that cannot fail proves nothing.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.edge.bus import Bus, JudgeEgress, PatternHandle
from mas.runtime.kernel import control, egress_gate, ingress_step
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import trace
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    HitlApprove,
    HitlResolve,
    LifecycleAbort,
    LifecyclePause,
    LifecycleResume,
    OperatorSteerReceived,
    UserInputReceived,
)
from test_kernel_invariants import _PARAMS, PATTERNS, SCENARIOS, HoldTools

pytestmark = pytest.mark.no_cassette

_ALLOWED = {GovDecision.ALLOW, GovDecision.LOG, GovDecision.MODIFY}


# --- what the scenarios feed ---------------------------------------------------------------------------------------


def _boom(command: Any, config: Any) -> Any:  # noqa: ARG001
    raise RuntimeError("the pattern raised")


def _tool_wait(kernel: RuntimeKernel) -> int:
    return next(w.correlation_id for w in kernel.q.calls.waits if w.kind == "TOOL")


def _start_tool(kernel: RuntimeKernel) -> None:
    kernel.transition(UserInputReceived(user_turn_id="t1", text="go"))
    kernel.transition(CtxAssemblyComplete())
    cid = kernel.run.allocated_high
    kernel.transition(
        EngineIoReturn(correlation_id=cid, response_kind="MODEL_TEXT", next_step="TOOL_CALL", tool_name="t")
    )


def _answer(kernel: RuntimeKernel, resolution: HitlResolveChoice) -> None:
    kernel.transition(HitlResolve(request_id=next(iter(kernel.q.holds.by_id)), resolution=resolution))


def _lifecycle_mid_tool() -> None:
    kernel = RuntimeKernel()
    _start_tool(kernel)
    kernel.transition(LifecyclePause())
    cid = kernel.run.events[-1].correlation_id
    kernel.transition(
        EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="late")
    )
    kernel.transition(LifecyclePause())  # already paused
    kernel.transition(OperatorSteerReceived(steer_id="s0", context_text="x"))  # paused: ignored
    kernel.transition(LifecycleResume())
    kernel.transition(LifecycleResume())  # already running
    kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="again"))  # mid turn
    kernel.transition(HitlApprove())  # names no request and none is pending: refused
    kernel.transition(LifecycleAbort())
    kernel.transition(OperatorSteerReceived(steer_id="s2", context_text="x"))  # stopped
    kernel.transition(LifecycleAbort())


def _hold_pause_answer_resume() -> None:
    kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools()))
    _start_tool(kernel)
    kernel.transition(OperatorSteerReceived(steer_id="s1", context_text="x"))  # a human answer is pending: refused
    kernel.transition(LifecyclePause())
    _answer(kernel, HitlResolveChoice.ALLOW)  # while paused: kept
    _answer(kernel, HitlResolveChoice.BLOCK)  # stricter: kept
    _answer(kernel, HitlResolveChoice.ALLOW)  # milder: ignored
    kernel.transition(LifecycleResume())
    kernel.transition(HitlResolve(request_id=999, resolution=HitlResolveChoice.ALLOW))  # no such request


def _hold_pause_abort() -> None:
    kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools()))
    _start_tool(kernel)
    kernel.transition(LifecyclePause())
    kernel.transition(LifecycleAbort())


def _hold_skip_and_block() -> None:
    for choice in (HitlResolveChoice.SKIP, HitlResolveChoice.BLOCK, HitlResolveChoice.TERMINATE):
        kernel = RuntimeKernel(config=KernelConfig(egress_governance_plugin=HoldTools()))
        _start_tool(kernel)
        _answer(kernel, choice)


def _abandon() -> None:
    kernel = RuntimeKernel()
    _start_tool(kernel)
    kernel.abandon_turn()


def _fault() -> None:
    kernel = RuntimeKernel(config=KernelConfig(executors={PatternHandle: _boom}))
    kernel.transition(UserInputReceived(user_turn_id="t1", text="go"))  # idle: nothing to end
    kernel.q.dp = kernel.q.dp.__class__.CTX_BUILD
    kernel.transition(CtxAssemblyComplete())  # busy


DIRECT: dict[str, Callable[[], None]] = {
    "lifecycle": _lifecycle_mid_tool,
    "hold-pause-answer-resume": _hold_pause_answer_resume,
    "hold-pause-abort": _hold_pause_abort,
    "hold-skip-block-terminate": _hold_skip_and_block,
    "abandon": _abandon,
    "fault": _fault,
}


def _all_scenarios() -> Iterator[None]:
    for scenario in DIRECT.values():
        scenario()
        yield
    for pattern, cls in PATTERNS.items():
        for make in SCENARIOS.values():
            for _ in make(cls, pattern):
                pass
            yield


# --- 1. every fired row is observed --------------------------------------------------------------------------------


class _Lookups(dict):
    """The memo of the table, as the one place that fires rows reads it: it keeps every key asked, and decides."""

    def __init__(self, log: list[tuple[str, ...]]) -> None:
        super().__init__()
        self.log = log

    def get(self, key: tuple[str, ...], default: Any = None) -> Any:  # noqa: ARG002
        self.log.append(key)
        return control.decide(*key)


def _fired_and_observed(run: Callable[[], Any]) -> tuple[list[tuple[str, ...]], list[dict[str, Any]]]:
    fired: list[tuple[str, ...]] = []
    seen: list[dict[str, Any]] = []
    old_memo = control.memo
    control.memo = _Lookups(fired)
    old_trace = trace.set_trace(True, sink=lambda e: seen.append(e) if e.get("machine") == "kernel" else None)
    try:
        run()
    finally:
        trace.set_trace(old_trace if old_trace else None)
        control.memo = old_memo
    return fired, seen


def _check_rows(fired: list[tuple[str, ...]], seen: list[dict[str, Any]]) -> None:
    assert len(seen) == len(fired), f"{len(fired)} rows fired, {len(seen)} events"
    for number, (key, event) in enumerate(zip(fired, seen, strict=True), start=1):
        assert (event["input"], *event["reads"]) == key, f"event {number} is not the row fired {number}"
        assert event["row"] == control.decide(*key).row
        assert event["machine"] == "kernel" and event["version"] and "instance" in event and "cause" in event


def _everything() -> None:
    for _ in _all_scenarios():
        pass
    # a session takes a checkpoint (the table ``checkpoint`` decides alone: no kernel state moves)
    for stage, was in (("begin", "active"), ("end", "paused"), ("end", "active")):
        control.checkpoint_status(stage, was)


def test_every_row_that_fires_is_exactly_one_event_in_order() -> None:
    fired, seen = _fired_and_observed(_everything)
    _check_rows(fired, seen)
    assert len(fired) > 500


def test_the_scenarios_reach_every_table_of_the_kernel() -> None:
    fired, _seen = _fired_and_observed(_everything)
    reached = {key[0] for key in fired}
    assert reached == set(control.events()), sorted(set(control.events()) - reached)


def test_every_row_name_is_the_row_of_the_table() -> None:
    control.events()
    for event, rows in control._table.items():
        assert [move.row for _guards, move in rows] == [f"{event}.{n}" for n in range(1, len(rows) + 1)]


def test_an_event_says_which_kernel_and_what_it_was_handling() -> None:
    _fired, seen = _fired_and_observed(lambda: _abandon())
    assert {e["instance"] for e in seen} and all(e["instance"] for e in seen)
    assert {e["cause"] for e in seen} >= {"CtxAssemblyComplete", "EngineIoReturn"}


def test_a_dropped_emission_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    real = trace.row
    calls = [0]

    def lossy(key: tuple[str, ...], move: Any) -> None:
        calls[0] += 1
        if calls[0] % 7:
            real(key, move)

    monkeypatch.setattr(trace, "row", lossy)
    fired, seen = _fired_and_observed(_lifecycle_mid_tool)
    with pytest.raises(AssertionError, match="rows fired"):
        _check_rows(fired, seen)


def test_a_doubled_emission_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    real = trace.row

    def twice(key: tuple[str, ...], move: Any) -> None:
        real(key, move)
        real(key, move)

    monkeypatch.setattr(trace, "row", twice)
    fired, seen = _fired_and_observed(_lifecycle_mid_tool)
    with pytest.raises(AssertionError):
        _check_rows(fired, seen)


def test_an_emission_of_another_row_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    real = trace.row
    other = control.decide("pause", "paused", "idle", "none")

    def wrong(key: tuple[str, ...], move: Any) -> None:
        real(key, other if key[0] == "verdict" else move)

    monkeypatch.setattr(trace, "row", wrong)
    fired, seen = _fired_and_observed(_lifecycle_mid_tool)
    with pytest.raises(AssertionError):
        _check_rows(fired, seen)


def test_a_row_fired_outside_the_carrier_is_not_possible() -> None:
    """Rows are fired by ``Carrier.carry`` and nowhere else: no other code reads the table's rows."""
    src = Path(control.__file__).parent
    for path in src.glob("*.py"):
        if path.name == "control.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"_table", "_memo"}:
                raise AssertionError(f"{path.name}:{node.lineno} reads the rows of the table")
            if isinstance(node, ast.Attribute) and node.attr == "decide" and isinstance(node.value, ast.Name):
                if node.value.id == "control":
                    raise AssertionError(f"{path.name}:{node.lineno} fires a row without the carrier")


# --- 2. every call is judged ---------------------------------------------------------------------------------------


class _Judged:
    """Everything the kernel does about a call, in order: what governance answered, what was sent, what was kept."""

    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []

    def judge_egress(self, command: JudgeEgress, answer: Any) -> None:
        decision = answer[0] if isinstance(answer, tuple) else None
        self.log.append(("judged", command.view.correlation_id, decision))

    def judge_ingress(self, ctx: Any, decision: Any) -> None:
        self.log.append(("ingress", ctx.correlation_id, getattr(decision, "action", None)))


def _record(monkeypatch: pytest.MonkeyPatch, judged: _Judged) -> None:
    real_ask = Bus.ask

    def ask(self: Bus, command: Any) -> Any:
        answer = real_ask(self, command)
        if isinstance(command, JudgeEgress):
            judged.judge_egress(command, answer)
        return answer

    monkeypatch.setattr(Bus, "ask", ask)
    real_ingress = ingress_step.run_ingress_validate_envelope

    def ingress(ctx: Any, **kw: Any) -> Any:
        decision = real_ingress(ctx, **kw)
        judged.judge_ingress(ctx, decision)
        return decision

    monkeypatch.setattr(ingress_step, "run_ingress_validate_envelope", ingress)
    control.events()  # the table adds the words it writes itself to the carriers
    real_invoke = egress_gate._Sent.words["invoke"]

    def invoke(self: Any) -> None:
        judged.log.append(("sent", self.authorized.cid, self.authorized.view.op))
        real_invoke(self)

    monkeypatch.setitem(egress_gate._Sent.words, "invoke", invoke)


def _check_judged(judged: _Judged, *, governed: bool = True) -> int:
    """Every send is preceded by the answer of governance for that call, the last one being a go."""
    last: dict[int, Any] = {}
    sent = 0
    for entry in judged.log:
        if entry[0] == "judged":
            last[entry[1]] = entry[2]
        elif entry[0] == "sent":
            sent += 1
            assert entry[1] in last or not governed, f"call {entry[1]} ({entry[2]}) was sent and never judged"
            if governed:
                assert last[entry[1]] in _ALLOWED, f"call {entry[1]} was sent after the answer {last[entry[1]]}"
    return sent


def _check_every_send_is_seen(judged: _Judged, egress_cids: list[int]) -> None:
    """What reached the engine (the symbols the driver got) is what the one sender sent: no other path made one."""
    sent = sorted(e[1] for e in judged.log if e[0] == "sent")
    assert sorted(egress_cids) == sent


@pytest.mark.parametrize("scenario", list(SCENARIOS))
@pytest.mark.parametrize("name", _PARAMS)
def test_no_call_is_sent_unjudged_in_any_scenario(monkeypatch: pytest.MonkeyPatch, name: str, scenario: str) -> None:
    judged = _Judged()
    _record(monkeypatch, judged)
    reached: list[int] = []
    for _inst, tr in SCENARIOS[scenario](PATTERNS[name], name):
        reached += [s.correlation_id for step in tr.steps for s in step.egress if isinstance(s, InvokeEngineIo)]
    sent = _check_judged(judged)
    assert sent == len(reached)
    _check_every_send_is_seen(judged, reached)


def test_no_call_is_sent_unjudged_on_the_direct_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    judged = _Judged()
    _record(monkeypatch, judged)
    for scenario in DIRECT.values():
        scenario()
    assert _check_judged(judged) >= 3


def _skip_the_judgement(
    monkeypatch: pytest.MonkeyPatch, *, only_when: Callable[[Any], bool] = lambda ctx: True
) -> None:
    real = egress_gate.run_egress_authorize_envelope

    def lax(ctx: Any) -> GovDecision:
        if only_when(ctx):
            return GovDecision.ALLOW  # the call goes without governance having been asked
        return real(ctx)

    monkeypatch.setattr(egress_gate, "run_egress_authorize_envelope", lax)


@pytest.mark.parametrize("scenario", ["plain", "hold-approve", "batch-retry"])
def test_a_mutant_that_skips_the_judgement_of_a_call_is_found(monkeypatch: pytest.MonkeyPatch, scenario: str) -> None:
    judged = _Judged()
    _record(monkeypatch, judged)
    _skip_the_judgement(monkeypatch)
    name = "react"
    for _ in SCENARIOS[scenario](PATTERNS[name], name):
        pass
    with pytest.raises(AssertionError, match="never judged"):
        _check_judged(judged)


def test_a_mutant_that_lets_the_answer_of_a_human_through_unjudged_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """The held call is judged once (hold) and, after the human's allow, again under its own id: skip only that."""
    judged = _Judged()
    _record(monkeypatch, judged)
    _skip_the_judgement(monkeypatch, only_when=lambda ctx: ctx.hitl_gov_override)
    for _ in SCENARIOS["hold-approve"](PATTERNS["react"], "react"):
        pass
    with pytest.raises(AssertionError, match="sent after the answer"):
        _check_judged(judged)


def test_a_mutant_that_sends_a_call_a_governance_plugin_held_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """The verdict row is honoured: a send after a ``hitl`` answer is the failure the check names."""
    judged = _Judged()
    _record(monkeypatch, judged)
    real = control.decide("verdict", "hitl", "tool", "left")
    allow = control.decide("verdict", "allow", "tool", "left")
    assert real != allow
    held = control._table["verdict"]
    monkeypatch.setitem(control._table, "verdict", tuple((g, allow if m is real else m) for g, m in held))
    monkeypatch.setattr(control, "memo", {})
    monkeypatch.setattr(control, "_memo", control.memo)
    for _ in SCENARIOS["hold-approve"](PATTERNS["react"], "react"):
        pass
    with pytest.raises(AssertionError, match="sent after the answer"):
        _check_judged(judged)


def _committed_cids(kernel: RuntimeKernel) -> set[int]:
    return {r.correlation_id for r in kernel.run.events if not r.placeholder}


def test_no_result_enters_the_ledger_unjudged(monkeypatch: pytest.MonkeyPatch) -> None:
    judged = _Judged()
    _record(monkeypatch, judged)
    for name in ("plain", "hold-approve", "ingress-hold", "batch-retry", "pause-resume"):
        for inst, _tr in SCENARIOS[name](PATTERNS["react"], "react"):
            seen = {e[1] for e in judged.log if e[0] == "ingress"}
            assert _committed_cids(inst.kernel) <= seen, name


def test_a_mutant_that_commits_a_result_unjudged_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    judged = _Judged()
    _record(monkeypatch, judged)

    def lax(ctx: Any, **kw: Any) -> IngressGovDecision:  # noqa: ARG001
        return IngressGovDecision(action=GovernanceAction.ALLOW)  # the chain is not asked, nobody is told

    monkeypatch.setattr(ingress_step, "run_ingress_validate_envelope", lax)
    inst = next(iter(SCENARIOS["plain"](PATTERNS["react"], "react")))[0]
    seen = {e[1] for e in judged.log if e[0] == "ingress"}
    assert not _committed_cids(inst.kernel) <= seen


def test_a_sent_call_has_one_constructor_and_it_is_the_sender() -> None:
    """The engine call is built in one place of the kernel (the word ``invoke`` of ``kernel.yaml``, said only by the
    rows of ``send``): a second one is a path that may not have been judged."""
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    root = Path(control.__file__).parent
    builders = []
    for path in sorted(root.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "InvokeEngineIo":
                builders.append(path.name)
    assert builders == []  # no code builds one: the table does
    data = safe_yaml_load(control.TABLE_FILE.read_text(encoding="utf-8"))
    assert [w for w, body in data["words"].items() if body.get("make") == "InvokeEngineIo"] == ["invoke"]
    senders = [e for e, rows in data["events"].items() if any("invoke" in r.get("out", ()) for r in rows)]
    assert senders == ["send"]
    assert control.CARRIED["send"].__name__ == "_Sent"


def test_no_pattern_builds_an_engine_call() -> None:
    """A design pattern asks for a call (it schedules one); the kernel judges and sends it."""
    patterns = Path(__file__).parents[2] / "library-standard" / "src" / "mas" / "library" / "standard" / "plugins"
    root = patterns / "design_patterns"
    assert root.is_dir(), f"the design patterns are not at {root}"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "InvokeEngineIo":
                raise AssertionError(f"{path} builds an InvokeEngineIo")
