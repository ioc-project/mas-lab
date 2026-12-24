#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from mas.library.standard.lib.llm_scheduler import (
    SchedulerPolicy,
    current_policy,
    install_policy,
    llm_slot,
    reset_policy,
    wait_summary,
    wait_totals,
)
from mas.library.standard.plugins.infra.llm_cache import LlmCacheMiddleware
from mas.library.standard.plugins.infra.llm_scheduler import LlmSchedulerMiddleware
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


def install_overrides(overrides) -> None:
    """Install scheduler overrides as the process's run settings (what the CLI does from the environment)."""
    from mas.library.standard.lib.llm_scheduler import ENV_OVERRIDES
    from mas.runtime import settings

    settings.install_default(
        {name: str(overrides[key]) for name, (key, _) in ENV_OVERRIDES.items() if key in (overrides or {})}
    )


@dataclass
class _SlowEngine:
    delay_s: float = 0.15
    calls: int = 0
    peak: int = 0
    _inflight: int = 0
    model: str = "gpt-test"

    def exchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return f"preview:{op}:{correlation_id}"

    def reset_turn_state(self) -> None:
        return None

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        self._inflight += 1
        self.peak = max(self.peak, self._inflight)
        self.calls += 1
        await asyncio.sleep(self.delay_s)
        self._inflight -= 1
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="MODEL_TEXT",
            next_step="STOP",
            text=f"live-{self.calls}",
        )


@pytest.fixture(autouse=True)
def _reset_scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    install_overrides({"state_path": str(tmp_path / "sched.json")})
    reset_policy()
    yield
    reset_policy()
    install_overrides(None)


async def test_scheduler_caps_in_flight(tmp_path: Path) -> None:
    inner = _SlowEngine()
    engine = LlmSchedulerMiddleware.wrap(
        inner,
        {
            "max_in_flight": 1,
            "requests_per_minute": 0,
            "state_path": str(tmp_path / "sched.json"),
            "timeout_s": 5,
        },
    )
    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")
    errors: list[BaseException] = []

    async def _run() -> None:
        try:
            await engine.ainvoke(io)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    await asyncio.gather(*(_run() for _ in range(3)))
    assert not errors
    assert inner.calls == 3
    assert inner.peak == 1


async def test_cache_outer_skips_scheduler(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.json"
    inner = _SlowEngine(delay_s=0.0)
    scheduled = LlmSchedulerMiddleware.wrap(
        inner,
        {
            "max_in_flight": 1,
            "state_path": str(tmp_path / "sched.json"),
        },
    )
    engine = LlmCacheMiddleware.wrap(scheduled, {"cache_path": str(cache_path)})
    io = InvokeEngineIo(correlation_id=1, op="LLM_CALL")
    first = await engine.ainvoke(io)
    second = await engine.ainvoke(io)
    assert first.text == second.text == "live-1"
    assert inner.calls == 1


def test_llm_slot_noops_without_policy() -> None:
    reset_policy()
    with llm_slot(model="x") as key:
        assert key is None


def test_scheduler_wrap_keeps_policy_on_the_instance() -> None:
    reset_policy()
    inner = _SlowEngine(delay_s=0)
    wrapped = LlmSchedulerMiddleware.wrap(inner, {"max_in_flight": 3})
    assert wrapped.policy is not None
    assert wrapped.policy.max_in_flight == 3
    assert current_policy() is None


def test_max_in_flight_zero_is_unlimited(tmp_path: Path) -> None:
    policy = SchedulerPolicy.from_params(
        {
            "max_in_flight": 0,
            "requests_per_minute": 0,
            "state_path": str(tmp_path / "sched.json"),
        }
    )
    assert policy.max_in_flight == 0
    assert not policy.enabled()
    install_policy(policy)
    with llm_slot(model="x", policy=policy) as key:
        assert key is None


def test_policy_keys_shard_by_model(tmp_path: Path) -> None:
    policy = SchedulerPolicy.from_params(
        {
            "max_in_flight": 1,
            "keys": ["model"],
            "state_path": str(tmp_path / "sched.json"),
        }
    )
    install_policy(policy)
    started = threading.Event()
    release_first = threading.Event()
    b_entered = threading.Event()
    order: list[str] = []

    def _a() -> None:
        with llm_slot(model="a", policy=policy):
            order.append("a-in")
            started.set()
            release_first.wait(timeout=2)
            order.append("a-out")

    def _b() -> None:
        started.wait(timeout=2)
        with llm_slot(model="b", policy=policy):
            order.append("b")
            b_entered.set()

    ta = threading.Thread(target=_a)
    tb = threading.Thread(target=_b)
    ta.start()
    tb.start()
    started.wait(timeout=2)
    assert b_entered.wait(timeout=2), "model b waited behind model a's slot"
    assert "a-out" not in order
    release_first.set()
    ta.join()
    tb.join()


_MP_HOLD = """
import json, sys, time
from pathlib import Path
from mas.library.standard.lib.llm_scheduler import SchedulerPolicy, install_policy, llm_slot
state, out, delay = sys.argv[1], sys.argv[2], float(sys.argv[3])
policy = SchedulerPolicy.from_params({
    "max_in_flight": 1,
    "state_path": state,
    "timeout_s": 10,
    "keys": ["model"],
})
install_policy(policy)
with llm_slot(model="shared", policy=policy):
    held = {"start": time.time(), "end": 0.0}
    time.sleep(delay)
    held["end"] = time.time()
Path(out).write_text(json.dumps(held), encoding="utf-8")
"""


def test_acquire_times_out_when_slot_held(tmp_path: Path) -> None:
    from mas.library.standard.lib.llm_scheduler import acquire

    policy = SchedulerPolicy.from_params(
        {
            "max_in_flight": 1,
            "timeout_s": 0.2,
            "state_path": str(tmp_path / "sched.json"),
            "keys": ["model"],
        }
    )
    with llm_slot(model="x", policy=policy):
        with pytest.raises(TimeoutError, match="llm_scheduler timed out"):
            acquire(model="x", policy=policy)


def test_dead_pid_lease_does_not_block(tmp_path: Path) -> None:
    state_path = tmp_path / "sched.json"
    state_path.write_text(
        json.dumps(
            {
                "buckets": {
                    "model=x": {
                        "tokens": 0,
                        "updated": time.time(),
                        "leases": [{"pid": 2**31 - 1, "since": time.time()}],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    policy = SchedulerPolicy.from_params(
        {
            "max_in_flight": 1,
            "state_path": str(state_path),
            "keys": ["model"],
            "timeout_s": 30,
        }
    )
    with llm_slot(model="x", policy=policy) as key:
        assert key == "model=x"


def test_multiprocess_shares_file_state(tmp_path: Path) -> None:
    state_path = tmp_path / "sched.json"
    a_out = tmp_path / "a.json"
    b_out = tmp_path / "b.json"
    cmd = [sys.executable, "-c", _MP_HOLD]
    procs = [
        subprocess.Popen([*cmd, str(state_path), str(a_out), "0.2"]),
        subprocess.Popen([*cmd, str(state_path), str(b_out), "0.2"]),
    ]
    for proc in procs:
        assert proc.wait(timeout=10) == 0
    a = json.loads(a_out.read_text(encoding="utf-8"))
    b = json.loads(b_out.read_text(encoding="utf-8"))
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"])
    assert overlap <= 0.05


def test_scheduler_ignores_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MAS_LLM_RPM": "99",
        "MAS_LLM_MAX_IN_FLIGHT": "77",
        "MAS_LLM_SCHEDULER_USER": "env-user",
        "MAS_LLM_SCHEDULER_PROVIDER": "env-provider",
        "MAS_LLM_SCHEDULER_STATE": "/nonexistent/env.json",
    }.items():
        monkeypatch.setenv(name, value)
    pol = SchedulerPolicy.from_params({"max_in_flight": 3, "user": "spec-user"})
    assert pol.max_in_flight == 3
    assert pol.requests_per_minute == 0.0
    assert pol.user == "spec-user"
    assert pol.provider == ""
    assert "env.json" not in str(pol.state_path)


def test_overrides_win_over_params_and_clear() -> None:
    install_overrides({"max_in_flight": 2, "requests_per_minute": 30, "user": "cli", "provider": "p"})
    pol = SchedulerPolicy.from_params({"max_in_flight": 9, "rpm": 5, "user": "spec"})
    assert (pol.max_in_flight, pol.requests_per_minute, pol.user, pol.provider) == (2, 30.0, "cli", "p")
    install_overrides(None)
    pol = SchedulerPolicy.from_params({"max_in_flight": 9, "rpm": 5, "user": "spec"})
    assert (pol.max_in_flight, pol.requests_per_minute, pol.user) == (9, 5.0, "spec")


def test_default_user_never_replaces_an_override() -> None:
    from mas.library.standard.lib.llm_scheduler import default_user

    with default_user("experiment-a"):
        assert SchedulerPolicy.from_params({}).user == "experiment-a"
        install_overrides({"user": "cli"})
        with default_user("experiment-b"):
            assert SchedulerPolicy.from_params({}).user == "cli"
    install_overrides(None)
    assert SchedulerPolicy.from_params({}).user == "default"


class _Clock:
    """A clock the scheduler reads instead of the machine's: ``sleep`` moves it, nothing else does."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    from mas.library.standard.lib import llm_scheduler
    from mas.runtime.driver.executors import clock as e_clock

    fake = _Clock()
    monkeypatch.setattr(llm_scheduler, "time", fake)
    monkeypatch.setattr(e_clock, "monotonic", fake.monotonic)  # deadlines and waits go through E-CLOCK
    monkeypatch.setattr(e_clock, "sleep", fake.sleep)
    return fake


def _release_times(policy: SchedulerPolicy, clock: _Clock, calls: int) -> list[float]:
    stamps: list[float] = []
    for _ in range(calls):
        with llm_slot(model="m", provider="p", policy=policy):
            stamps.append(clock.now)
    return stamps


def test_burst_one_spaces_calls_evenly(clock: _Clock) -> None:
    policy = SchedulerPolicy.from_params({"max_in_flight": 0, "requests_per_minute": 1800, "burst": 1})  # 30/s
    stamps = _release_times(policy, clock, 16)
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert gaps == pytest.approx([1 / 30] * 15, abs=0.006)  # one token every 1/30 s: the sleep is capped at 5 ms steps


def test_without_burst_the_bucket_holds_a_minute_of_calls_and_lets_them_through_at_once(clock: _Clock) -> None:
    policy = SchedulerPolicy.from_params({"max_in_flight": 0, "requests_per_minute": 1800})
    assert _release_times(policy, clock, 16) == [clock.now] * 16  # the clock never moved: no call waited


def test_the_callers_do_not_change_what_the_bucket_hands_out(clock: _Clock) -> None:
    policy = SchedulerPolicy.from_params({"max_in_flight": 0, "requests_per_minute": 1800})
    granted: list[int] = []

    def worker() -> None:
        for _ in range(4):
            with llm_slot(model="m", provider="p", policy=policy):
                granted.append(1)

    pool = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in pool]
    [t.join() for t in pool]
    assert len(granted) == 16 and clock.now == 1_000_000.0


def test_what_pacing_cost_the_calls_is_counted_across_processes(tmp_path: Path) -> None:
    state = tmp_path / "sched.json"
    install_overrides({"state_path": str(state)})
    before = wait_totals()
    assert before == (0, 0.0, 0)
    code = (
        "import sys; from mas.library.standard.lib.llm_scheduler import SchedulerPolicy, llm_slot\n"
        "p = SchedulerPolicy.from_params({'max_in_flight': 0, 'requests_per_minute': 1200, 'burst': 1,"
        " 'state_path': sys.argv[1]})\n"
        "for _ in range(5):\n"
        "    with llm_slot(model='m', provider='p', policy=p): pass\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", code, str(state)]) for _ in range(2)]
    assert all(proc.wait(timeout=20) == 0 for proc in procs)
    calls, seconds, slow = wait_totals()
    assert calls == 10 and seconds > 0.2 and slow == 0  # the second process waited behind the first
    text = wait_summary(before, (calls, seconds, slow))
    assert text.startswith("10 calls paced, mean wait") and "waited over 1 s" in text
    assert wait_summary((10, 1.0, 0), (10, 1.0, 0)) == ""


def test_a_call_that_cannot_get_a_slot_in_time_fails_instead_of_waiting_on() -> None:
    """The bound on the delay is ``timeout_s``: past it the call raises, it is not released in a burst."""
    policy = SchedulerPolicy.from_params({"max_in_flight": 0, "requests_per_minute": 30, "burst": 1, "timeout_s": 0.3})
    with llm_slot(model="m", provider="p", policy=policy):
        pass
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        with llm_slot(model="m", provider="p", policy=policy):  # the next token is two seconds away
            pass
    assert time.monotonic() - began < 1.0


def test_a_slot_wait_has_no_bound_unless_timeout_s_is_set() -> None:
    # kills: the old 300 s default coming back, or a set timeout_s being ignored
    assert SchedulerPolicy.from_params({}).timeout_s is None
    assert SchedulerPolicy.from_params({"timeout_s": 5}).timeout_s == 5.0


def test_a_zero_slot_wait_is_refused_not_read_as_another_value() -> None:
    # kills: timeout_s 0 silently becoming 0.05 s
    with pytest.raises(ValueError, match="timeout_s"):
        SchedulerPolicy.from_params({"timeout_s": 0})


def test_policy_from_pipeline_installs_nothing_and_an_owner_gets_its_own_buckets(tmp_path: Path) -> None:
    from mas.library.standard.lib.llm_scheduler import current_policy, policy_from_pipeline, reset_policy

    reset_policy()
    policy = policy_from_pipeline(
        [{"layer": "llm_scheduler", "params": {"max_in_flight": 3, "state_path": str(tmp_path / "s.json")}}]
    )
    assert policy is not None and policy.max_in_flight == 3
    assert current_policy() is None
    assert policy_from_pipeline([]) is None
    own = policy.for_owner("pipeline")
    assert own.max_in_flight == 3 and own.keys == ("provider", "model", "user")
    assert policy.bucket_key(model="m", provider="p") != own.bucket_key(model="m", provider="p")


def _scripted_slot(
    monkeypatch: pytest.MonkeyPatch, waits: list[float | None], timeout_s: float | None = None, late: bool = False
):
    """Both runners over the same scripted store answers: the sleeps each one asks for, and the end."""
    import asyncio

    from mas.library.standard.lib import llm_scheduler as ls

    def run(kind: str):
        script, napped, calls = list(waits), [], []

        # the clock: the call began at 0; with ``late``, every later reading is past the deadline
        def now() -> float:
            calls.append(1)
            return 5.0 if late and len(calls) > 1 else 0.0

        monkeypatch.setattr(ls.clock, "monotonic", now)
        monkeypatch.setattr(ls, "_try_take", lambda *_a, **_k: script.pop(0))
        monkeypatch.setattr(ls.clock, "sleep", napped.append)

        async def asleep(seconds: float) -> None:
            napped.append(seconds)

        monkeypatch.setattr(ls.clock, "asleep", asleep)
        policy = SchedulerPolicy(max_in_flight=1, timeout_s=timeout_s)
        try:
            if kind == "sync":
                got = ls.acquire(model="m", policy=policy)
            else:
                got = asyncio.run(ls.acquire_async(model="m", policy=policy))
        except TimeoutError as exc:
            got = f"timeout: {exc}"
        return got, napped

    return run("sync"), run("async")


def test_acquire_twins_wait_the_same_then_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, aio = _scripted_slot(monkeypatch, [0.01, 0.02, None])
    assert sync == aio
    assert sync[0] == "provider=default|model=m"
    assert len(sync[1]) == 2


def test_acquire_twins_time_out_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, aio = _scripted_slot(monkeypatch, [0.5, 0.5, 0.5], timeout_s=1.0, late=True)
    assert sync == aio
    assert sync[0].startswith("timeout: llm_scheduler timed out")
