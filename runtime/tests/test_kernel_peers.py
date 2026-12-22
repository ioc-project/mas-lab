#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The peer states are one cell moved by one table; the table says what the scattered functions used to say."""

from __future__ import annotations

import itertools

import pytest
from mas.runtime.kernel import peers as peers_mod
from mas.runtime.kernel.peers import DEFAULT, Peers, step
from mas.runtime.kernel.state import QProduct, end_turn
from mas.runtime.kernel.types import (
    CtxState,
    HitlHold,
    MemoryState,
    ModelState,
    SessionState,
    ToolState,
    TransportState,
)

KINDS = ("MODEL_TEXT", "TOOL_RESULT", "ERROR", "TRANSPORT_ACK")
OPS = ("LLM_CALL", "TOOL_CALL", "MEMORY_OP", "TRANSPORT_MSG")
CONTRACTS = {"LLM_CALL": "model", "TOOL_CALL": "tool", "MEMORY_OP": "memory", "TRANSPORT_MSG": "transport"}


# ---- the functions the table replaces, as they were written (one per peer), kept here as the reference ----
def _model_on_ingress(s: ModelState, kind: str) -> ModelState:
    if s != ModelState.CALLING:
        return s
    return ModelState.ERROR if kind == "ERROR" else ModelState.DONE


def _tool_on_ingress(s: ToolState, kind: str) -> ToolState:
    if s != ToolState.EXECUTING:
        return s
    return ToolState.ERROR if kind == "ERROR" else ToolState.DONE


def _memory_on_ingress(s: MemoryState) -> MemoryState:
    return MemoryState.DONE if s in {MemoryState.QUERYING, MemoryState.WRITING} else s


def _transport_on_ingress(s: TransportState, kind: str) -> TransportState:
    if s == TransportState.SENDING:
        s = TransportState.AWAITING_ACK
    if s == TransportState.AWAITING_ACK and kind == "TRANSPORT_ACK":
        return TransportState.IDLE
    return s


def _every(**domains: list) -> list[Peers]:
    names = list(domains)
    return [DEFAULT._replace(**dict(zip(names, combo, strict=True))) for combo in itertools.product(*domains.values())]


STATES = _every(
    model=list(ModelState),
    tool=list(ToolState),
    memory=list(MemoryState),
    transport=list(TransportState),
    session=list(SessionState),
    ctx=list(CtxState),
)


def _data() -> dict:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    return safe_yaml_load(peers_mod.TABLE_FILE.read_text(encoding="utf-8"))


def test_the_table_has_an_event_for_every_use() -> None:
    assert {"start", "end", "ingress", "evaluated", "turn_ended", "gov_failed", "call_sent"} <= set(_data()["events"])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("preempt", [False, True])
def test_an_accepted_return_moves_the_peers_that_waited_for_it(kind: str, preempt: bool) -> None:
    for p in STATES:
        got = step(p, "ingress", kind=kind, preempt=preempt)
        assert got.session == p.session  # nothing moves it
        assert got.memory == _memory_on_ingress(p.memory)
        assert got.transport == _transport_on_ingress(p.transport, kind)
        assert got.model == (ModelState.IDLE if preempt else _model_on_ingress(p.model, kind))
        assert got.tool == _tool_on_ingress(p.tool, kind)
        assert got.ctx == p.ctx


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("kind", KINDS)
def test_a_contract_call_starts_and_ends_the_peer_it_names(op: str, kind: str) -> None:
    contract = CONTRACTS[op]
    for p in STATES:
        began = step(p, "start", contract=contract)
        assert began.tool == (ToolState.EXECUTING if contract == "tool" else p.tool)
        assert began.model == (ModelState.CALLING if contract == "model" else p.model)
        assert began.memory == (MemoryState.QUERYING if contract == "memory" else p.memory)
        assert began.transport == (TransportState.SENDING if contract == "transport" else p.transport)
        ended = step(p, "end", contract=contract, op=op, kind=kind)
        assert ended.tool == (_tool_on_ingress(p.tool, kind) if contract == "tool" else p.tool)
        assert ended.model == (_model_on_ingress(p.model, kind) if contract == "model" else p.model)
        assert ended.memory == (_memory_on_ingress(p.memory) if contract == "memory" else p.memory)
        assert ended.transport == (_transport_on_ingress(p.transport, kind) if contract == "transport" else p.transport)


def test_a_call_that_leaves_sets_the_posture_of_its_kind() -> None:
    for op, inflight, tool, control in (
        ("TOOL_CALL", "TOOL", ToolState.EXECUTING, "EXECUTE"),
        ("LLM_CALL", "MODEL", ToolState.IDLE, "IDLE"),
        ("MEMORY_OP", "NONE", ToolState.IDLE, "IDLE"),
        ("TRANSPORT_MSG", "NONE", ToolState.IDLE, "IDLE"),
    ):
        got = step(DEFAULT._replace(tool=ToolState.DONE, control_phase="AUTHZ"), "call_sent", op=op)
        assert (got.inflight_kind, got.tool, got.control_phase) == (inflight, tool, control)
        assert got.model == (ModelState.CALLING if op == "LLM_CALL" else ModelState.IDLE)
        assert got.memory == (MemoryState.QUERYING if op == "MEMORY_OP" else MemoryState.IDLE)
        assert got.transport == (TransportState.SENDING if op == "TRANSPORT_MSG" else TransportState.IDLE)


def test_a_failed_governance_loses_the_call_in_flight_and_rests_the_rest() -> None:
    for p in STATES:
        got = step(p._replace(gov_state="AUTHZ_EGRESS"), "gov_failed")
        assert got.gov_state == "ERROR"
        assert got.model == (ModelState.ERROR if p.model == ModelState.CALLING else ModelState.IDLE)
        assert got.tool == (ToolState.ERROR if p.tool == ToolState.EXECUTING else ToolState.IDLE)
        assert (got.ctx, got.inflight_kind, got.control_phase) == (CtxState.IDLE, "NONE", "IDLE")


@pytest.mark.parametrize("gov", ["IDLE", "HITL_PENDING", "ERROR"])
def test_a_turn_end_rests_every_peer_and_keeps_a_failed_governance(gov: str) -> None:
    busy = Peers(
        ModelState.CALLING,
        ToolState.EXECUTING,
        CtxState.COMMITTED,
        MemoryState.DONE,
        SessionState.ACTIVE,
        TransportState.SENDING,
        "EXECUTE",
        "TOOL",
        "RECORDING",
        gov,
    )
    assert step(busy, "turn_ended") == DEFAULT._replace(gov_state="ERROR" if gov == "ERROR" else "IDLE")


def test_a_governance_that_reads_a_hold_waits_for_the_last_answer() -> None:
    held = DEFAULT._replace(gov_state="HITL_PENDING")
    assert step(held, "hold_cleared", holds_left=True) is held
    assert step(held, "hold_cleared", holds_left=False).gov_state == "IDLE"
    assert step(DEFAULT, "hold_cleared", holds_left=False) is DEFAULT
    assert step(held, "hold_scheduled", holds_left=False).gov_state == "AUTHZ_EGRESS"
    assert step(held, "hold_scheduled", holds_left=True) is held
    for decision, goes_on in (("ALLOW", True), ("LOG", True), ("BLOCK", False), ("TERMINATE", False), ("HITL", False)):
        got = step(DEFAULT._replace(gov_state="AUTHZ_EGRESS"), "authorized", decision=decision)
        assert (got.gov_state == "VALIDATING") is goes_on
    failed = DEFAULT._replace(gov_state="ERROR")
    assert step(failed, "authorized", decision="ALLOW") is failed
    assert step(failed, "authz_egress") is failed
    assert step(failed, "validated", held=False) is failed
    assert step(failed, "authz_ingress", held=False) is failed
    assert step(DEFAULT, "authz_ingress", held=False).gov_state == "AUTHZ_INGRESS"
    assert step(DEFAULT, "authz_ingress", held=True) is DEFAULT


def test_a_result_that_arrives_after_a_failed_governance_leaves_it_failed() -> None:
    q = QProduct()
    q.peer("gov_failed")
    q.peer("authz_ingress", held=False)
    q.peer("validated", held=False)
    assert q.gov_state == "ERROR"
    q.peer("turn_ended")
    assert q.gov_state == "ERROR"  # visible after its turn
    q.peer("ctx_collecting")  # and not a latch: the next turn asks governance afresh
    assert q.gov_state == "IDLE"


def test_every_state_a_row_waits_for_is_one_a_row_can_set() -> None:
    """A row that reads a state nothing ever sets is a dead row: it can never fire."""
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    data = safe_yaml_load(peers_mod.TABLE_FILE.read_text(encoding="utf-8"))
    set_to: dict[str, set[str]] = {name: {str(f["init"])} for name, f in data["fields"].items()}
    for body in data["events"].values():
        for row in body["rows"]:
            for name, value in row["set"].items():
                set_to[name].add(str(value))
    for event, body in data["events"].items():
        for number, row in enumerate(body["rows"]):
            for key, want in (row.get("when") or {}).items():
                if key in set_to and not isinstance(want, dict):
                    named = {str(v) for v in (want if isinstance(want, list) else [want])}
                    assert named & set_to[key], f"{event}#{number}: {key} is never {sorted(named)}, the row is dead"


def test_an_event_that_no_row_takes_leaves_the_cell_itself() -> None:
    assert step(DEFAULT, "evaluated") is DEFAULT
    assert step(DEFAULT, "ctx_assembled") is DEFAULT


def test_an_unknown_event_or_a_wrong_argument_is_an_error_not_a_no_op() -> None:
    with pytest.raises(KeyError):
        step(DEFAULT, "no_such_event")
    with pytest.raises(TypeError):
        step(DEFAULT, "start")
    with pytest.raises(TypeError):
        step(DEFAULT, "start", contract="tool", extra=1)


def test_a_table_that_names_a_state_that_does_not_exist_is_refused() -> None:
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    data = safe_yaml_load(peers_mod.TABLE_FILE.read_text(encoding="utf-8"))
    assert peers_mod._compile(data)
    data["events"]["gov_idle"]["rows"] = [{"set": {"gov_state": "NO_SUCH"}}]
    with pytest.raises(ValueError, match="not a value of gov_state"):
        peers_mod._compile(data)
    data = safe_yaml_load(peers_mod.TABLE_FILE.read_text(encoding="utf-8"))
    data["events"]["gov_idle"]["rows"] = [{"when": {"nowhere": "x"}, "set": {"gov_state": "IDLE"}}]
    with pytest.raises(ValueError, match="neither a field nor an argument"):
        peers_mod._compile(data)


def test_the_properties_read_and_write_the_cell() -> None:
    q = QProduct()
    q.peers = q.peers._replace(model=ModelState.CALLING)
    q.peers = q.peers._replace(gov_state="ERROR")
    assert q.peers.model == ModelState.CALLING and q.model == ModelState.CALLING
    assert q.peers.gov_state == "ERROR"
    q.peer("turn_ended")
    assert q.peers == DEFAULT._replace(gov_state="ERROR")


def test_a_pause_keeps_the_hold_and_puts_its_posture_back() -> None:
    q = QProduct()
    q.apply("holds", "open", hold=HitlHold(request_id=7, pending_schedule="TOOL_CALL", tool_name="t"))
    q.peers = q.peers._replace(model=ModelState.CALLING)
    end_turn(q, keep_holds=True)
    assert (q.model, q.tool, q.gov_state, q.inflight_kind, q.control_phase) == (
        ModelState.IDLE,
        ToolState.WAIT_GOV,
        "HITL_PENDING",
        "TOOL",
        "AUTHZ",
    )


def test_a_snapshot_shares_the_cell() -> None:
    import copy

    q = QProduct()
    q.peers = q.peers._replace(model=ModelState.CALLING)
    assert copy.deepcopy(q).peers is q.peers
