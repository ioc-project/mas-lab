#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The product of the timer, the queue and the slot is mutation-tested: the real inbox host, broken in one place
each, turns the invariants of the machine kit red, and the real host passes."""

from __future__ import annotations

from mas.testkit import machines
from mas.testkit.contracts.machine import MachineSubject, load_target, run_invariants, subject_for
from mas.testkit.contracts.machine_drivers import HostFlowDriver


def _verdicts(only: list[str] | None = None) -> dict[str, str]:
    """The real host gets the driver's whole patience (a worker starved by a busy machine is not a lost wake-up); a
    broken host never answers, so its run gives up early."""
    cls, name = load_target("host_flow")
    patience = HostFlowDriver.LIMIT
    if only is not None:
        HostFlowDriver.LIMIT = 0.5
    try:
        return {i: v for i, _, v, _ in run_invariants(subject_for(cls, name, {"depth": 4}), only)}
    finally:
        HostFlowDriver.LIMIT = patience


def test_the_real_host_runs_the_three_machines_as_the_product_says() -> None:
    assert {v for v in _verdicts().values()} == {"ok"}


def test_the_product_table_is_total_and_has_eight_states() -> None:
    m = machines.get("host_flow")
    assert m.problems() == []
    assert len(m.reachable().states) == 8


def test_a_host_that_never_wakes_its_worker_is_caught(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    monkeypatch.setattr(ReceiveHost, "_wake", lambda self, agent_id, session: None)
    assert _verdicts(["MC-02"])["MC-02"] == "fail"  # a message to an idle slot never begins a turn


def test_a_host_that_takes_its_queue_one_message_at_a_time_is_caught(monkeypatch) -> None:
    from mas.library.standard.plugins.receive_api.inbox import Inbox

    real = Inbox.take
    monkeypatch.setattr(Inbox, "take", lambda self, view: list(real(self, view))[:1])
    assert _verdicts(["MC-01"])["MC-01"] == "fail"  # the next turn leaves a message waiting


def test_a_host_that_drops_a_message_that_waits_is_caught(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    monkeypatch.setattr(ReceiveHost, "_enqueue_only", lambda self, *a, **k: None)
    assert _verdicts(["MC-01"])["MC-01"] == "fail"


def test_a_host_that_leaves_the_slot_busy_after_a_turn_is_caught(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    monkeypatch.setattr(ReceiveHost, "_leave", lambda self, key, context="": None)
    assert _verdicts(["MC-01", "MC-02"]) != {"MC-01": "ok", "MC-02": "ok"}


def test_a_timer_that_puts_no_message_when_due_is_caught(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    def silent(self, key, token):
        with self._lock:
            if self._timers.get(key, (0.0, None))[1] is token:
                del self._timers[key]  # gone, and nothing was put

    monkeypatch.setattr(ReceiveHost, "_fire_timer", silent)
    assert "fail" in _verdicts(["MC-01", "MC-02"]).values()


def test_a_replaced_timer_that_still_puts_its_message_is_caught(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    real = ReceiveHost._fire_timer

    def forgetful(self, key, token):  # does not look at the token: a replaced timer fires too
        with self._lock:
            self._timers.setdefault(key, (0.0, token))
            token = self._timers[key][1]
        return real(self, key, token)

    monkeypatch.setattr(ReceiveHost, "_fire_timer", forgetful)
    assert _verdicts(["MC-02"])["MC-02"] == "fail"


def test_a_driver_that_cannot_reach_the_host_is_a_failure_not_a_hang() -> None:
    class Dead(HostFlowDriver):
        LIMIT = 0.05

        def __init__(self) -> None:
            super().__init__()
            self.host._wake = lambda *a: None  # type: ignore[method-assign]

    subject = MachineSubject(machines.get("host_flow"), "host_flow", Dead, 3)
    assert run_invariants(subject, ["MC-02"])[0][2] == "fail"
