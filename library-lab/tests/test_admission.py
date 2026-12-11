#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Admission plugins: when a run may start. No model call is held back; a refused run ends in error."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from mas.lab.benchmark.execution.retry import lab_run_error_is_retryable, run_with_retrier
from mas.lab.benchmark.execution.roles import CallMeter, validated_plugin
from mas.lab.lab.config import ExperimentAdmissionSpec

REFUSED = "LLM request failed: HTTP 403 (model 'm' at h): 403 Forbidden. The call was gateway refused (a gateway)."


def _gauss(ceiling: int, **params):
    plugin = validated_plugin("admission", "gauss", {"target": 100, **params})
    plugin.start(ceiling, lambda: 0)
    return plugin


async def _peak(plugin, n: int) -> int:
    live, peak = 0, 0

    async def one() -> None:
        nonlocal live, peak
        async with plugin.slot():
            live += 1
            peak = max(peak, live)
            await asyncio.sleep(0.01)
            live -= 1

    await asyncio.gather(*(one() for _ in range(n)))
    return peak


def _measure(plugin, n: int, rate: float, windows: int = 20, jitter: float = 0.0) -> None:
    """``n`` runs in flight, together sending ``rate`` calls per second, for some windows."""
    plugin.in_flight = n
    for i in range(windows):
        plugin.observe(rate * (1 + jitter * (-1) ** i) / n, n)


def test_the_default_is_fixed_and_params_are_checked() -> None:
    assert ExperimentAdmissionSpec.from_dict(None).plugin == "fixed"
    assert ExperimentAdmissionSpec.from_dict({"plugin": "gauss", "params": {"target": 5}}).params == {"target": 5}
    with pytest.raises(ValueError, match="unknown"):
        ExperimentAdmissionSpec.from_dict({"plugin": "nope"})
    with pytest.raises(ValueError, match="unknown key"):
        ExperimentAdmissionSpec.from_dict({"plugin": "fixed", "params": {"limit": 3}})
    with pytest.raises(ValueError, match="target"):
        ExperimentAdmissionSpec.from_dict({"plugin": "gauss"})
    with pytest.raises(ValueError, match="epsilon"):
        ExperimentAdmissionSpec.from_dict({"plugin": "gauss", "params": {"target": 5, "epsilon": 0.6}})


@pytest.mark.asyncio
async def test_fixed_admits_the_ceiling_at_once_and_keeps_up_with_a_large_plan() -> None:
    plugin = validated_plugin("admission", "fixed", {})
    plugin.start(3, lambda: 0)
    assert await _peak(plugin, 9) == 3
    plugin.start(4, lambda: 0)

    async def quick() -> None:
        async with plugin.slot():
            await asyncio.sleep(0)

    t = time.monotonic()
    await asyncio.gather(*(quick() for _ in range(4000)))  # one wake per release, not one per waiter
    assert time.monotonic() - t < 1.5  # the notify-all version took 2.4 s


@pytest.mark.asyncio
async def test_gauss_admits_few_runs_until_it_has_a_measure() -> None:
    plugin = _gauss(4, start=2)
    assert await _peak(plugin, 6) == 2


def test_gauss_admits_while_the_load_and_its_margin_fit_under_the_target() -> None:
    plugin = _gauss(64, growth=10)  # target 100 calls/s, 3 sigma
    _measure(plugin, 4, 40.0)  # 10 calls/s per run, no variance
    assert plugin.credit == 6  # 4+6 runs at 10/s send 100
    slow = _gauss(64)  # the default: a window adds at most half the runs in flight
    _measure(slow, 4, 40.0)
    assert slow.credit == 2
    plugin = _gauss(64)
    _measure(plugin, 8, 80.0)
    assert plugin.credit == 2  # 10 runs send 100


def test_gauss_keeps_a_margin_that_grows_with_the_variance_and_with_epsilon() -> None:
    calm, noisy, loose = _gauss(64), _gauss(64), _gauss(64, epsilon=0.1)
    _measure(calm, 8, 60.0)
    _measure(noisy, 8, 60.0, jitter=0.25)
    _measure(loose, 8, 60.0, jitter=0.25)
    assert noisy.deviation > 0.3 and calm.deviation == 0
    assert noisy.credit < calm.credit
    assert loose.credit > noisy.credit  # a larger epsilon tolerates more risk


def test_gauss_stays_near_the_target_when_runs_are_added_each_window() -> None:
    """The reviewer's case: 1 call/s per run, target 12, windows of 1 s, the plugin fills what it is given."""
    plugin = _gauss(64, target=12, start=1)
    n = 1
    for _ in range(40):
        plugin.in_flight = n
        plugin.observe(1.0, n)
        n = min(n + plugin.credit, 64)
    assert 10 <= n <= 12  # never above the 12 calls/s the endpoint takes


def test_the_margin_is_the_deviation_of_the_total_not_of_the_mean() -> None:
    """Runs sending Poisson calls: the sum of n runs has a deviation sqrt(n * lambda), whatever n is."""
    import random

    rnd = random.Random(1)
    for n in (4, 16, 64):
        plugin = _gauss(1000, target=10**6)
        plugin.in_flight = n
        for _ in range(3000):
            total = sum(rnd.expovariate(1.0) for _ in range(n))  # n runs, an exponential rate each
            plugin.observe(total / n, n)
        # per-run deviation is 1 whatever n; the total's deviation is sqrt(n)
        assert 0.8 < plugin.deviation < 1.25


def test_gauss_does_not_grow_when_the_meter_reads_zero() -> None:
    plugin = _gauss(64, start=2)
    plugin.in_flight = 2
    for _ in range(10):
        plugin.observe(0.0, 2)
    assert plugin.credit == 0  # 2 in flight already, and nothing measured: no growth


@pytest.mark.parametrize("per_run", [0.2, 5.0, 40.0, 400.0])
def test_gauss_never_stalls_with_nothing_running_whatever_a_run_sends(per_run: float) -> None:
    plugin = _gauss(64, target=20)
    _measure(plugin, 10, per_run * 10, jitter=0.3)  # even a single run is over the target at 40 or 400
    plugin.in_flight = 0
    plugin.decide()
    assert plugin.credit >= 1


@pytest.mark.asyncio
async def test_short_runs_do_not_stall_the_batch() -> None:
    plugin = validated_plugin("admission", "gauss", {"target": 20, "window_s": 0.01})
    plugin.start(50, lambda: 0)  # a meter that reads zero is the worst case: the batch must still finish

    async def quick() -> None:
        async with plugin.slot():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(asyncio.gather(*(quick() for _ in range(300))), timeout=10)


def test_a_refusal_cut_heals_toward_the_configured_target() -> None:
    plugin = _gauss(64, target=100)
    _measure(plugin, 8, 60.0)
    plugin.in_flight = 7
    plugin.on_outcome("error", REFUSED)
    cut = plugin.target
    assert cut < 100
    plugin.in_flight = 8
    for _ in range(120):
        plugin.observe(7.5, 8)
    assert plugin.target > cut and plugin.target > 95  # a spurious refusal does not cost the batch


def test_sigmas_or_epsilon_set_the_margin_and_not_both() -> None:
    assert _gauss(8, sigmas=2).z == 2
    assert _gauss(8, sigmas=0).z == 0  # allowed: with paced calls the margin only costs delay
    with pytest.raises(ValueError, match="sigmas"):
        validated_plugin("admission", "gauss", {"target": 5, "sigmas": -1})
    assert _gauss(8).z == 3
    assert abs(_gauss(8, epsilon=0.00135).z - 3.0) < 0.01
    with pytest.raises(ValueError, match="not both"):
        validated_plugin("admission", "gauss", {"target": 5, "sigmas": 3, "epsilon": 0.01})
    tight, loose = _gauss(64, sigmas=5), _gauss(64, sigmas=1)
    _measure(tight, 8, 60.0, jitter=0.2)
    _measure(loose, 8, 60.0, jitter=0.2)
    assert loose.credit > tight.credit


@pytest.mark.asyncio
async def test_a_window_adds_at_most_a_share_of_the_runs_in_flight() -> None:
    plugin = _gauss(1000, target=10**6, growth=0.5)  # the target allows everything
    _measure(plugin, 8, 16.0)
    assert plugin.credit == 4
    plugin.in_flight = 12
    for _ in range(4):
        plugin.on_start()
    assert plugin.credit == 0  # the budget of the window is used
    plugin.observe(2.0, 12)
    assert plugin.credit == 6
    plugin._ticker.cancel()


def test_the_summary_says_how_much_of_the_target_was_used() -> None:
    plugin = _gauss(64, target=100)
    assert "no window" in plugin.summary()
    plugin.windows, plugin.rate_sum, plugin.rate_max, plugin.above = 10, 400.0, 60.0, 1
    assert "40% of the target" in plugin.summary() and "10.0% of windows above" in plugin.summary()


def test_the_params_refuse_values_that_stall_or_crash() -> None:
    for params in ({"target": float("nan")}, {"target": 5, "window_s": float("inf")}, {"target": 5, "epsilon": 1e-17}):
        with pytest.raises(ValueError):
            validated_plugin("admission", "gauss", params)


@pytest.mark.asyncio
async def test_a_gateway_refusal_lowers_the_target_to_the_load_it_had_and_never_to_nothing() -> None:
    plugin = _gauss(64, target=100)
    plugin.on_outcome("error", REFUSED)  # before any measure: nothing to learn from
    assert plugin.target == 100
    _measure(plugin, 8, 60.0)  # 7.5 calls/s per run
    plugin.in_flight = 7  # one run left: it was part of 8
    plugin.on_outcome("error", REFUSED)
    plugin.on_outcome("error", REFUSED)
    assert plugin.target == pytest.approx(60.0)
    plugin.on_outcome("error", "LLM request failed: HTTP 500 from LLM provider")
    assert plugin.target == pytest.approx(60.0)  # another error is not congestion
    plugin.observe(7.5, 7)
    plugin.in_flight = 0
    plugin.on_outcome("error", REFUSED)  # a later window can cut again, and never below one run's rate
    assert plugin.target >= plugin.mean


@pytest.mark.asyncio
async def test_a_slot_is_not_leaked_when_the_plugin_fails_to_start_a_run() -> None:
    plugin = _gauss(4)
    plugin.calls = lambda: 1 / 0
    with pytest.raises(ZeroDivisionError):
        async with plugin.slot():
            pass
    assert plugin.in_flight == 0


@pytest.mark.asyncio
async def test_the_ticker_measures_the_calls_the_host_counts() -> None:
    calls, now = [0], [0.0]

    async def sleep(_s: float) -> None:
        now[0] += 1.0
        calls[0] += 20
        await asyncio.sleep(0)

    plugin = validated_plugin("admission", "gauss", {"target": 100})
    plugin.clock, plugin.sleep = lambda: now[0], sleep
    plugin.start(8, lambda: calls[0])
    async with plugin.slot():
        for _ in range(3):
            await asyncio.sleep(0)
        assert round(plugin.mean) == 20 and plugin.seen >= 1  # one run in flight sends 20 calls/s
    assert plugin._ticker is None  # the ticker ends with the last run


def test_only_the_classifiers_own_sentence_is_a_gateway_refusal_in_a_failure_text() -> None:
    from mas.runtime.reliability.classify import is_gateway_refused_text

    assert is_gateway_refused_text(REFUSED)
    assert not is_gateway_refused_text("the model wrote: gateway refused")


def test_the_call_meter_counts_model_calls_from_any_thread() -> None:
    meter = CallMeter()
    records = [{"kind": "llm_call_start"}, {"kind": "llm_call_end"}, {"kind": "tool_call_start"}] * 1000
    threads = [threading.Thread(target=lambda: [meter.note(r) for r in records]) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert meter.count() == 4000


@pytest.mark.asyncio
async def test_a_gateway_refused_run_ends_in_error_once_and_a_later_round_retries_it() -> None:
    executor = validated_plugin("executor", "native", {})
    retrier = validated_plugin("retrier", "native", {"max_attempts": 3, "backoff_s": 0})
    calls = {"n": 0}

    def do_run(_d: float = 0.0) -> dict:
        calls["n"] += 1
        return {"status": "ok", "content": REFUSED}

    out = await run_with_retrier(executor, retrier, do_run)
    assert (out.status, calls["n"], out.attempts) == ("error", 1, 1)
    assert "gateway refused" in out.error and "run left in error" in out.error
    assert lab_run_error_is_retryable(out.error, status="error")  # `runs retry` decides from the text
