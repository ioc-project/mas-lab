#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The retry and slot tables: well formed, their claims hold on the walk, and the loops that run them keep the
observable behaviour (tries, waits, timeout) while the waiting itself goes through E-CLOCK."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.library.standard.lib import llm_scheduler
from mas.library.standard.lib.retry import RetryPolicy, acall_with_retry, call_with_retry
from mas.runtime.driver.executors import clock
from mas.runtime.machines import spec, trace
from mas.runtime.reliability.classes import CircuitOpenError, ClassifiedFailure, FailureClass
from mas.runtime.reliability.tables import Run, table


@pytest.mark.parametrize("name", ["retry", "slot"])
def test_table_is_well_formed_and_keeps_its_claims(name: str) -> None:
    machine = table(name)
    assert machine.problems() == []
    assert spec.check_properties(machine) == []
    assert machine.dead_rules() == []


def test_retry_table_is_bounded_and_says_the_words() -> None:
    run = Run("retry", attempts=3)
    assert run.fire("start") == "call"
    assert [run.fire("retryable_fail"), run.fire("tick")] == ["wait", "call"]
    assert [run.fire("retryable_fail"), run.fire("tick")] == ["wait", "call"]
    assert run.fire("retryable_fail") == "exhausted"  # the third try failed: no fourth call
    first = Run("retry", attempts=3)
    first.fire("start")
    assert first.fire("final_fail") == "refused"
    over = Run("retry", attempts=1)
    over.fire("start")
    assert over.fire("retryable_fail") == "refused"  # one try, never tried again


def test_slot_table_times_out_only_on_expired() -> None:
    run = Run("slot")
    assert [run.fire("busy"), run.fire("tick"), run.fire("expired")] == ["sleep", "poll", "timeout"]
    assert Run("slot").fire("granted") == "hold"


def _flaky(failures: int) -> Any:
    left = [failures]

    def call() -> str:
        if left[0]:
            left[0] -= 1
            raise ClassifiedFailure("x", failure_class=FailureClass.TRANSIENT, code="T")
        return "ok"

    return call


def test_every_step_of_a_retry_is_observed_and_waits_go_through_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(clock, "sleep", sleeps.append)
    events: list[dict[str, Any]] = []
    old = trace.set_trace(["retry"], sink=events.append)
    try:
        policy = RetryPolicy(max_attempts=4, backoff_s=0.5, backoff_multiplier=2.0, jitter=False)
        assert call_with_retry(_flaky(2), policy=policy, classify=lambda e: e) == "ok"  # type: ignore[arg-type,return-value]
    finally:
        trace.set_trace(old)
    assert sleeps == [0.5, 1.0]
    assert [(e["input"], e["out"]) for e in events] == [
        ("start", "call"),
        ("retryable_fail", "wait"),
        ("tick", "call"),
        ("retryable_fail", "wait"),
        ("tick", "call"),
        ("ok", "return"),
    ]
    assert all(e["machine"] == "retry" for e in events)


def test_a_failed_call_is_never_called_more_than_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "sleep", lambda _s: None)
    calls = [0]

    def boom() -> str:
        calls[0] += 1
        raise ClassifiedFailure("x", failure_class=FailureClass.TRANSIENT, code="T")

    with pytest.raises(ClassifiedFailure):
        call_with_retry(boom, policy=RetryPolicy(max_attempts=3, backoff_s=0, jitter=False), classify=lambda e: e)  # type: ignore[arg-type,return-value]
    assert calls[0] == 3


def test_an_open_circuit_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "sleep", lambda _s: pytest.fail("an open circuit is not waited on"))
    calls = [0]

    def shut() -> str:
        calls[0] += 1
        raise CircuitOpenError("t", reset_timeout_s=1.0)

    with pytest.raises(CircuitOpenError):
        call_with_retry(shut, policy=RetryPolicy(max_attempts=4), classify=lambda e: e)  # type: ignore[arg-type,return-value]
    assert calls[0] == 1


def test_async_loop_waits_through_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []

    async def fake(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(clock, "asleep", fake)

    async def flaky() -> str:
        if len(sleeps) < 2:
            raise ClassifiedFailure("x", failure_class=FailureClass.UNAVAILABLE, code="U")
        return "ok"

    policy = RetryPolicy(max_attempts=4, backoff_s=0.25, jitter=False)
    assert asyncio.run(acall_with_retry(flaky, policy=policy, classify=lambda e: e)) == "ok"  # type: ignore[arg-type,return-value]
    assert sleeps == [0.25, 0.5]


def test_jitter_is_the_clocks_and_stays_within_a_quarter() -> None:
    assert all(1.0 <= clock.jitter(1.0) <= 1.25 for _ in range(50))
    assert RetryPolicy(backoff_s=1.0, jitter=True).delay_for(0) >= 1.0


def test_slot_wait_times_out_on_the_clock_and_sleeps_never_past_the_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    now = [100.0]
    naps: list[float] = []
    monkeypatch.setattr(clock, "monotonic", lambda: now[0])
    monkeypatch.setattr(clock, "sleep", lambda s: (naps.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(llm_scheduler, "_try_take", lambda *_a, **_k: 0.4)  # the store never has a slot
    pol = llm_scheduler.SchedulerPolicy(max_in_flight=1, timeout_s=1.0, state_path=tmp_path / "s.json")
    with pytest.raises(TimeoutError, match="timed out waiting for slot"):
        llm_scheduler.acquire(policy=pol)
    assert naps == pytest.approx([0.4, 0.4, 0.2])


def test_breaker_table_is_well_formed_and_keeps_its_claims() -> None:
    machine = table("breaker")
    assert machine.problems() == []
    assert spec.check_properties(machine) == []


def test_breaker_steps_by_the_time_it_is_given() -> None:
    from mas.runtime.reliability.tables import step

    assert step("breaker", "closed", "admit", 0, 0, 0, 0)[1] == "pass"
    assert step("breaker", "open", "admit", 0, 0, 5.0, 30.0) == ("open", "refuse")
    assert step("breaker", "open", "admit", 0, 0, 30.0, 30.0) == ("half", "probe")
    assert step("breaker", "half", "admit", 0, 0, 1.0, 30.0) == ("half", "refuse")
    assert step("breaker", "closed", "fail_tracked", 1, 3, 0, 0) == ("closed", "count")
    assert step("breaker", "closed", "fail_tracked", 2, 3, 0, 0) == ("open", "trip")
    assert step("breaker", "half", "fail_other", 0, 3, 0, 0) == ("open", "reopen")
    assert step("breaker", "closed", "fail_other", 0, 3, 0, 0)[1] == "ignore"
    assert step("breaker", "half", "success")[0] == "closed"


def test_pace_table_is_well_formed_and_keeps_its_claims() -> None:
    machine = table("pace")
    assert machine.problems() == []
    assert spec.check_properties(machine) == []


def test_pace_pauses_on_a_streak_and_ignores_calls_while_cooling() -> None:
    from mas.runtime.reliability.tables import step

    assert step("pace", 0, "refused", 3, 0) == (1, "lower")
    assert step("pace", 1, "refused", 3, 0) == (2, "lower")
    assert step("pace", 2, "refused", 3, 0) == (3, "pause")
    assert step("pace", 3, "refused", 3, 1) == (3, "ignore")
    assert step("pace", 2, "clean", 3, 0) == (0, "raise")
    assert step("pace", 3, "resume", 3, 0) == (0, "resume")


@pytest.mark.parametrize("name", ["budget", "recovery"])
def test_budget_and_recovery_tables_are_well_formed_and_keep_their_claims(name: str) -> None:
    machine = table(name)
    assert machine.problems() == []
    assert spec.check_properties(machine) == []


def test_budget_names_the_first_ceiling_reached() -> None:
    from mas.runtime.reliability.tables import step

    inf = float("inf")

    def ask(**kw: float) -> str:
        base = dict(
            elapsed=0,
            session_cap=inf,
            tokens=0,
            tokens_cap=inf,
            unpriced=0,
            cost=0,
            cost_cap=inf,
            calls=0,
            calls_cap=inf,
        )
        return step("budget", "idle", "admit", *({**base, **kw}).values())[1]

    assert ask() == "ok"
    assert ask(calls=3, calls_cap=3) == "calls"
    assert ask(calls=3, calls_cap=3, tokens=9, tokens_cap=9) == "tokens"  # tokens come before calls
    assert ask(calls=3, calls_cap=3, elapsed=5, session_cap=5) == "session"  # and the session before both
    assert ask(cost_cap=1.0, unpriced=2) == "unpriced"
    assert ask(cost=1.0, cost_cap=1.0) == "cost"
    assert ask(calls=2, calls_cap=3) == "ok"


def test_recovery_retries_while_tries_are_left_and_rolls_back_a_repeat() -> None:
    from mas.runtime.reliability.tables import step

    assert step("recovery", "idle", "policy_retry", 1, 0, 0)[1] == "retry"
    assert step("recovery", "idle", "policy_retry", 0, 0, 0)[1] == "allow"
    assert step("recovery", "idle", "repeated", 3, 2, 2)[1] == "backtrack"
    assert step("recovery", "idle", "repeated", 3, 1, 2)[1] == "retry"
    assert step("recovery", "idle", "repeated", 0, 1, 2)[1] == "allow"
