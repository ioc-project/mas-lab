#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host as a product: the timer, the host flow, the activation slot and the scheduler, walked together.

Each table is checked alone by the kit. What none of them can say is whether the links join them: that a turn that
ends, however it ends, frees the slot, and that a queued batch starts the next turn.
"""

from __future__ import annotations

from collections import deque
from dataclasses import replace

from mas.runtime.machines.coupling import Network, load_coupling

NAMES = ("timer_inbox", "host_flow", "activation", "dp_scheduler")
# Every input from outside is fed, the delegations of the slot included: a message that reaches a slot which waits for
# an answer begins a turn like any other, and nothing but the end of that turn frees it (kernel-invariants#46). The
# operator's steer on an idle kernel is fed like the rest: the coupling routes it to ``host_flow.msg``
# (kernel-invariants#7).
NOT_FED: set[tuple[str, str]] = set()
QUEUE_CAP = 3


def _product() -> tuple[Network, list[tuple[str, str]]]:
    coupling = replace(load_coupling("host").assemble(), machines=NAMES)
    tables = {n: m.bounded() if any(v.domain is None for v in m.vars) else m for n, m in coupling.tables().items()}
    outside = [(m, i) for m, inputs in coupling.external.items() if m in NAMES for i in inputs if (m, i) not in NOT_FED]
    return Network(coupling, tables), outside


def _walk():
    """Every ``(before, input, trace, after)`` of the product from its initial state, the queue capped."""
    net, outside = _product()
    start = dict(net.states)
    seen = {tuple(sorted(start.items()))}
    todo = deque([start])
    while todo:
        before = todo.popleft()
        for machine, inp in outside:
            net.states = dict(before)
            if not net.tables[machine].in_scope(before[machine], inp):
                continue
            trace = net.feed(machine, inp)
            after = dict(net.states)
            yield before, (machine, inp), trace, after
            key = tuple(sorted(after.items()))
            if key not in seen and after["host_flow"][1] <= QUEUE_CAP and max(after["activation"]) <= QUEUE_CAP:
                seen.add(key)
                todo.append(after)


def test_no_step_of_the_product_is_refused_and_a_turn_that_ends_frees_the_slot() -> None:
    steps = 0
    for before, fed, trace, after in _walk():
        steps += 1
        if after["host_flow"][1] > QUEUE_CAP:
            continue  # the queue is capped by the walk, not by the table
        # a caller's delegation or answer that the slot refuses (past its limit, none awaited) is the slot's own door
        followed = trace[1:] if fed[0] == "activation" else trace
        assert all(d.accepted for d in followed), (fed, [(d.machine, d.input, d.out) for d in trace])
        if before["dp_scheduler"][0] != "IDLE" and after["dp_scheduler"][0] == "IDLE":
            assert any(d.machine == "activation" and d.input == "finish" for d in trace), (
                f"{fed}: the turn ended and the slot was not told: {[tuple(d) for d in trace]}"
            )
            assert any(d.machine == "host_flow" and d.input == "end" for d in trace), (
                f"{fed}: the host flow was not told"
            )
    assert steps > 500


def test_the_slot_is_active_exactly_while_a_turn_runs_and_the_scheduler_runs_only_in_a_turn() -> None:
    net, _ = _product()
    for _before, fed, _trace, after in _walk():
        if after["host_flow"][1] > QUEUE_CAP:
            continue
        host = net.tables["host_flow"].env(after["host_flow"])
        slot = net.tables["activation"].env(after["activation"])
        assert (host["slot"] == "active") == (slot["turns"] > 0), (fed, host, slot)
        if after["dp_scheduler"][0] != "IDLE":
            assert slot["turns"] > 0, (fed, slot)
        if slot["turns"] > 0:  # a slot that is busy has a turn that will end: the scheduler is in it (or at a hold)
            assert after["dp_scheduler"][0] != "IDLE", (fed, slot)


def test_a_queued_batch_starts_the_next_turn() -> None:
    net, _ = _product()
    for machine, inp in [("host_flow", "msg"), ("host_flow", "msg"), ("dp_scheduler", "ctx")]:
        net.feed(machine, inp)
    trace = net.feed("dp_scheduler", "llm_stop")
    assert [(d.machine, d.input, d.out) for d in trace[1:]] == [
        ("host_flow", "end", "batch"),
        ("activation", "finish", "drain"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "ask_ctx"),
    ]


def test_a_turn_that_is_paused_or_aborted_says_it_is_over_and_a_kernel_at_rest_says_nothing() -> None:
    net, _ = _product()
    net.feed("host_flow", "msg")
    assert [d.input for d in net.feed("dp_scheduler", "pause") if d.machine == "activation"] == ["finish"]
    assert net.feed("dp_scheduler", "abort")[0].out == "noop"
    rest, _ = _product()
    assert [d.machine for d in rest.feed("dp_scheduler", "abort")] == ["dp_scheduler"]


def test_a_steer_on_an_idle_agent_begins_a_turn_in_the_slot_and_on_a_busy_one_waits() -> None:
    """The operator's steer is a message to the slot: at an idle agent it begins the turn, in a turn it is queued."""
    net, _ = _product()
    begun = net.feed("host_flow", "msg")
    assert [(d.machine, d.out) for d in begun if d.machine in ("host_flow", "activation")] == [
        ("host_flow", "begin"),
        ("activation", "begin"),
    ]
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 1
    assert net.tables["dp_scheduler"].env(net.states["dp_scheduler"])["phase"] == "CTX_BUILD"
    waits = net.feed("host_flow", "msg")
    assert [(d.machine, d.out) for d in waits] == [("host_flow", "queued")]
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 1


def test_a_steer_on_an_idle_agent_is_a_message_to_the_host_and_the_scheduler_is_never_busy_in_an_idle_slot() -> None:
    """The coupling routes the idle steer through the host: slot and scheduler begin the turn together."""
    net, _ = _product()
    trace = net.feed("dp_scheduler", "steer")
    assert [(d.machine, d.input, d.out) for d in trace] == [
        ("host_flow", "msg", "begin"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "ask_ctx"),
    ]
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 1
    again = net.feed("host_flow", "msg")  # a message behind the steer's turn waits, as behind any turn
    assert [(d.machine, d.out) for d in again] == [("host_flow", "queued")]


def test_a_message_that_reaches_an_aborted_agent_is_answered_and_frees_the_slot() -> None:
    net, _ = _product()
    net.feed("host_flow", "msg")
    net.feed("dp_scheduler", "abort")
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 0
    trace = net.feed("host_flow", "msg")
    assert [(d.machine, d.input, d.out) for d in trace] == [
        ("host_flow", "msg", "begin"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "none"),
        ("host_flow", "end", "drain"),
        ("activation", "finish", "drain"),
    ]
    assert net.tables["host_flow"].env(net.states["host_flow"])["slot"] == "idle"
    assert net.tables["dp_scheduler"].env(net.states["dp_scheduler"])["ctrl"] == "stopped"


def test_a_message_that_reaches_a_slot_waiting_for_a_delegation_begins_a_turn_that_ends() -> None:
    """The slot waits for an answer (no turn runs): the message begins the turn in the scheduler, and its end frees the
    slot. It used to count a turn in the slot that the scheduler never started, so nothing ended it."""
    net, _ = _product()
    assert [(d.machine, d.out) for d in net.feed("activation", "delegate")] == [("activation", "wait")]
    begun = net.feed("host_flow", "msg")
    assert [(d.machine, d.input, d.out) for d in begun] == [
        ("host_flow", "msg", "begin"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "ask_ctx"),
    ]
    for machine, inp in [("dp_scheduler", "ctx"), ("dp_scheduler", "llm_stop")]:
        net.feed(machine, inp)
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 0
    assert net.tables["host_flow"].env(net.states["host_flow"])["slot"] == "idle"
    assert net.tables["dp_scheduler"].env(net.states["dp_scheduler"])["phase"] == "IDLE"


def test_a_message_that_reaches_a_paused_agent_frees_the_slot_and_the_paused_machine_says_nothing_else() -> None:
    """The one thing a paused scheduler says is ``turn_over`` (the slot that took the message is given back): its output
    stays ``none``, so no answer, call or message leaves it (kernel-invariants#43)."""
    net, _ = _product()
    net.feed("dp_scheduler", "pause")
    trace = net.feed("host_flow", "msg")
    assert [(d.machine, d.input, d.out) for d in trace] == [
        ("host_flow", "msg", "begin"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "none"),
        ("host_flow", "end", "drain"),
        ("activation", "finish", "drain"),
    ]
    assert net.tables["dp_scheduler"].env(net.states["dp_scheduler"])["ctrl"] == "paused"
    assert net.tables["activation"].env(net.states["activation"])["turns"] == 0
