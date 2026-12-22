#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The stores of the kernel (ledger, holds, calls, facts) are values moved by tables of operations."""

from __future__ import annotations

import copy

import pytest
from mas.runtime.kernel.calls import CALLS, Calls
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.facts import FACTS, Facts
from mas.runtime.kernel.holds import HOLDS, Holds
from mas.runtime.kernel.ledger import LEDGER, Ledger, RunEvent
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.kernel.state import QProduct, RunLedger, end_turn
from mas.runtime.kernel.store import FrozenDict, check_writes
from mas.runtime.kernel.types import HitlHold, OutboundWait
from mas.runtime.machines.gov import gov_clear_hitl, gov_enter_hitl_pending
from mas.runtime.schema.ingress import EngineIoReturn, LifecyclePause, UserInputReceived
from mas.testkit.contracts.pattern_seam import around

pytestmark = pytest.mark.no_cassette


def _row(cid: int) -> RunEvent:
    return RunEvent(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text=str(cid))


_BUSY_CALLS = Calls(
    waits=(OutboundWait(correlation_id=3, kind="TOOL", op="TOOL_CALL"),),
    pending_cid=3,
    tool_name="t",
    tool_args=FrozenDict({"k": 1}),
    by_cid=FrozenDict({3: ("t", {"k": 1})}),
    slots=FrozenDict({3: "call_1_0"}),
    call_id="call_1_1",
    batch=({"tool_name": "t", "tool_arguments": {}},),
    queued=({"tool_name": "u", "tool_arguments": {}, "call_id": "call_1_2"},),
)
_HOLD = HitlHold(request_id=5, pending_schedule="TOOL_CALL", tool_name="t")

# (store, a value to start from, the operations to run on it with their arguments)
CASES = [
    (
        LEDGER,
        Ledger((_row(1), _row(3)), 2, 3),
        [
            ("alloc", {}),
            ("append", {"row": _row(4)}),
            ("append_inflight", {"row": _row(2)}),
            ("placeholder", {"text": "n"}),
            (
                "interrupted",
                {
                    "cancelled": (7,),
                    "held": ((8, "t", {}, "call_x"),),
                    "calls": {7: ("t", {})},
                    "slots": {},
                    "queued": ({"tool_name": "u", "call_id": "call_y"},),
                    "still_queued": False,
                    "text": "cut off",
                    "not_run": "did not run",
                },
            ),
            ("restore", {"rows": (_row(1),), "allocated_high": 4, "next_seq": 1}),
        ],
    ),
    (
        HOLDS,
        Holds(FrozenDict({5: _HOLD})),
        [
            ("set", {"field": "by_id", "value": {}}),
            ("open", {"hold": HitlHold(request_id=6)}),
            ("release", {"request_id": 5}),
            ("release", {}),
            ("defer", {"request_id": 5, "answer": {"resolution": "ALLOW"}}),
            ("undefer", {"request_id": 5}),
            ("ended", {"keep": False}),
        ],
    ),
    (
        CALLS,
        _BUSY_CALLS,
        [
            ("set", {"field": "call_id", "value": "x"}),
            ("register", {"cid": 4, "kind": "TOOL", "op": "TOOL_CALL"}),
            ("dismiss", {"cid": 3}),
            ("clear_waits", {}),
            ("sent", {"cid": 4, "kind": "MODEL", "op": "LLM_CALL", "call_id": "call_1_3"}),
            ("bind", {"cid": 4, "name": "t", "args": {}}),
            ("unbind", {"cid": 3}),
            ("forget", {"cid": 3}),
            ("forget_all", {"cids": (3, 4)}),
            ("take_slot", {"cid": 3}),
            ("forget_batch", {}),
            ("pending_tool", {"name": "u", "args": {"a": 1}}),
            ("take_call_id", {}),
            ("queue", {"items": [{"tool_name": "v"}]}),
            ("queue_pop", {}),
            ("queue_clear", {}),
            ("ended", {"held": ((5, "TOOL_CALL"),)}),
        ],
    ),
    (
        FACTS,
        Facts(cot_pass=2, gov_retry_count=1, hitl_gov_override=True, call_cid=4, tool_blacklist=("a",)),
        [
            ("set", {"field": "cot_pass", "value": 3}),
            ("take", {"field": "call_cid"}),
            ("blacklist", {"tool": "b"}),
            ("blacklist", {"tool": "a"}),
            ("retried", {}),
            ("turn_started", {}),
            ("turn_ended", {}),
        ],
    ),
]


@pytest.mark.parametrize(
    ("store", "value", "op", "args"),
    [(s, v, op, a) for s, v, ops in CASES for op, a in ops],
    ids=[f"{s.name}.{op}" for s, _v, ops in CASES for op, _a in ops],
)
def test_an_operation_writes_only_the_fields_its_table_declares(store, value, op, args) -> None:
    # Kills: an operation that changes a field its row does not name, so a rollback or a reader cannot trust the table.
    before = copy.deepcopy(value)
    new, _answer = check_writes(store, value, op, **args)
    assert value == before  # the old value is the old value: an operation makes a new one
    assert type(new) is type(value)


def test_every_operation_of_every_store_is_run_by_the_cases() -> None:
    # Kills: an operation added to a table that no case holds to its declared writes.
    covered = {(s.name, op) for s, _v, ops in CASES for op, _a in ops}
    declared = {(s.name, op) for s, _v, _ops in CASES for op in s.ops}
    assert declared - covered == set()


def test_a_value_of_a_store_cannot_be_changed_in_place() -> None:
    q = QProduct()
    q.apply("calls", "bind", cid=1, name="t", args={})
    with pytest.raises(TypeError):
        q.pending_tools_by_cid[2] = ("u", {})
    with pytest.raises(AttributeError):
        q.tool_blacklist.append("x")  # a tuple
    with pytest.raises(AttributeError):
        q.queued_tools.append({})
    with pytest.raises(AttributeError):
        _HOLD.deferred = {"x": 1}  # type: ignore[misc]


def test_a_state_that_is_not_committed_leaves_the_stores_as_they_were() -> None:
    # Kills: a rollback that has to rebuild the stores: the values the step started from are still there, unchanged.
    q = QProduct()
    q.apply("calls", "register", cid=1, kind="TOOL", op="TOOL_CALL")
    run = RunLedger()
    run.append(_row(1))
    saved, mark = q.mark(), run.mark()
    q.apply("calls", "register", cid=2, kind="TOOL", op="TOOL_CALL")
    q.apply("facts", "blacklist", tool="x")
    run.append(_row(2))
    assert saved.calls is not q.calls and [w.correlation_id for w in saved.calls.waits] == [1]
    assert saved.facts.tool_blacklist == () and mark.rows == (run.events[0],)
    run.rewind(mark)
    assert [r.correlation_id for r in run.events] == [1] and run.max_seq() == 1


def test_a_snapshot_shares_every_store_and_the_data_of_the_pattern() -> None:
    q = QProduct()
    q.dp_data = {"plan": [1]}
    snap = q.mark()
    assert snap.calls is q.calls and snap.holds is q.holds and snap.facts is q.facts and snap.peers is q.peers
    assert snap.dp_data is q.dp_data  # a pattern returns new data: nothing changes the old
    q.dp_data = {"plan": [1, 2]}
    assert snap.dp_data == {"plan": [1]}


def test_a_failed_step_is_undone_without_touching_a_row() -> None:
    kernel = RuntimeKernel(config=KernelConfig())
    kernel.transition(UserInputReceived(user_turn_id="u1", text="hi"))
    rows = kernel.run.events
    with around(handle=lambda *_a: (_ for _ in ()).throw(RuntimeError("boom"))):
        out = kernel.transition(
            EngineIoReturn(correlation_id=1, response_kind="MODEL_TEXT", next_step="STOP", text="ok")
        )
    assert [e.code for e in out.egress] == ["PLUGIN_ERROR"]
    assert kernel.run.events == rows and kernel.run.max_seq() == 0


def test_ledger_ids_only_grow_and_a_batch_answer_goes_in_by_id() -> None:
    run = RunLedger()
    run.append(_row(1))
    run.append(_row(4))
    run.append_inflight(_row(3))
    assert [r.correlation_id for r in run.events] == [1, 3, 4]
    assert run.latest().correlation_id == 3  # the newest by sequence, not by position
    assert run.allocated_high == 4 and run.allocate_correlation_id() == 5
    with pytest.raises(ValueError):
        run.append(_row(2))
    with pytest.raises(ValueError):
        run.append_inflight(_row(3))
    assert [r.seq for r in run.events] == [1, 3, 2]


def test_register_and_dismiss_a_wait() -> None:
    q = QProduct()
    q.apply("calls", "register", cid=3, kind="MODEL", op="LLM_CALL")
    assert q.calls.has("MODEL") and q.calls.ids() == [3] and q.calls.is_waiting(3)
    q.apply("calls", "register", cid=0, kind="TOOL")  # an id that is not one is no wait
    q.apply("calls", "dismiss", cid=3)
    assert not q.calls.has() and q.calls.ids() == []


def test_parallel_tool_waits_are_tracked_together_and_the_call_just_sent_is_one_too() -> None:
    q = QProduct()
    q.apply("calls", "sent", cid=4, kind="TOOL", op="TOOL_CALL", call_id="call_1_0")
    q.apply("calls", "register", cid=5, kind="TOOL", op="TOOL_CALL")
    assert q.calls.ids() == [4, 5] and q.call_slots == {4: "call_1_0"}
    q.apply("calls", "dismiss", cid=4)
    assert q.calls.ids() == [5] and q.calls.pending_cid == 0 and q.calls.has("TOOL")
    only_sent = Calls(pending_cid=9)
    assert only_sent.ids() == [9] and only_sent.has("MODEL") and not only_sent.has("TOOL")


def test_a_hold_registers_and_clears_its_wait() -> None:
    q = QProduct()
    gov_enter_hitl_pending(q, request_id=9, pending_schedule="TOOL_CALL")
    assert [(w.kind, w.op) for w in q.calls.waits] == [("HITL", "TOOL_CALL")] and 9 in q.holds.by_id
    gov_clear_hitl(q)
    assert not q.calls.has("HITL") and not q.holds.by_id


def test_a_turn_that_ends_keeps_what_a_held_call_needs() -> None:
    q = QProduct()
    q.apply("calls", "bind", cid=7, name="t", args={})
    q.apply("calls", "queue", items=[{"tool_name": "u"}])
    q.apply("calls", "register", cid=7, kind="TOOL", op="TOOL_CALL")
    gov_enter_hitl_pending(q, request_id=8, pending_schedule="TOOL_CALL", tool_name="t")
    end_turn(q, keep_holds=True)
    assert [(w.kind, w.correlation_id) for w in q.calls.waits] == [("HITL", 8)]
    assert 7 in q.calls.by_cid and len(q.calls.queued) == 1 and 8 in q.holds.by_id
    end_turn(q)
    assert q.calls == Calls() and q.holds == Holds()


def test_a_pause_through_the_kernel_leaves_a_value_the_snapshot_still_holds() -> None:
    kernel = RuntimeKernel(config=KernelConfig())
    kernel.transition(UserInputReceived(user_turn_id="u1", text="hi"))
    frozen = kernel.freeze_cow()
    before = frozen.q.calls
    kernel.transition(LifecyclePause())
    assert frozen.q.calls is before


def test_an_interrupted_call_is_answered_once_and_the_queue_behind_it_says_it_did_not_run() -> None:
    args = {
        "cancelled": (7,),
        "held": ((8, "t", {"x": 1}, "call_h"),),
        "calls": {7: ("t", {})},
        "slots": {7: "call_c"},
        "queued": ({"tool_name": "u", "tool_arguments": {}, "call_id": "call_q"},),
        "still_queued": False,
        "text": "cut off",
        "not_run": "did not run",
    }
    ledger, done = LEDGER.step(Ledger(), "interrupted", **args)
    assert done == (7, 8)
    assert [(r.correlation_id, r.text, r.call_id) for r in ledger.rows] == [
        (7, "cut off", "call_c"),
        (8, "cut off", "call_h"),
        (9, "did not run", "call_q"),
    ]
    again, none = LEDGER.step(ledger, "interrupted", **args)  # a pause, then an abort: nothing is answered twice
    assert none == () and again.rows == ledger.rows
    kept, _ = LEDGER.step(Ledger(), "interrupted", **{**args, "still_queued": True})
    assert [r.correlation_id for r in kept.rows] == [7, 8]
