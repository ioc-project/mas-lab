#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Measurement-based admission on the rate of model calls, with a Gaussian overflow test.

Every ``window_s`` the plugin reads how many model calls the experiment started and divides by the run-seconds
of the window: the rate of one run, ``p`` calls per second, with a deviation ``s`` per run (after Augé,
Oueslati and Roberts 2011). Runs are taken as independent, so ``n`` runs send ``p * n`` with a deviation
``s * sqrt(n)``. The plugin admits more runs while

    p * n + z * s * sqrt(n)  <=  target        with  z = ``sigmas`` (3), or Phi^-1(1 - ``epsilon``)

``p`` is a rate per run, so it does not move when runs are added. A new run does not behave like the runs
that were measured (its first calls come in a burst), and a measure needs a window to appear, so a window adds
at most ``growth`` times the runs in flight (at least one): the experiment ramps up geometrically, each step
checked against the measure of the step before. (Counting a new run at a high rate until it is measured
instead cost utilisation and did not stop the start-up overshoot in simulation.) With no measure (the meter
reads zero) the plugin does not grow. It re-decides at each window and each time a run ends, and with nothing in
flight it always admits one run. No model call is held back; only the start of a run waits.

A gateway refusal means the endpoint takes less than ``target``: the plugin lowers its target to the load it had,
and the target then heals toward the configured one, so one spurious refusal does not cost the whole batch.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from statistics import NormalDist
from typing import Any

from mas.library.lab.plugins.admission._gate import GatedAdmission
from mas.runtime.reliability.classify import is_gateway_refused_text

logger = logging.getLogger(__name__)

_WEIGHT = 1 / 30  # each window moves the mean by this much (a memory of about 30 windows); a plain average before
_WARMUP = 3  # windows measured before the measure is trusted


def _positive(params: dict[str, Any], key: str, default: float | None, *, integer: bool = False) -> float:
    value = params.get(key, default)
    ok = isinstance(value, int) if integer else isinstance(value, (int, float))
    if value is None or isinstance(value, bool) or not ok or not math.isfinite(value) or value <= 0:
        raise ValueError(f"admission.params.{key} must be {'an integer' if integer else 'a finite number'} > 0")
    return value


class GaussAdmission(GatedAdmission):
    plugin_id = "gauss"
    PARAMS = frozenset({"target", "sigmas", "epsilon", "window_s", "growth", "start"})

    def __init__(self) -> None:
        super().__init__()
        self.configured = 0.0  # model calls per second the endpoint accepts, as configured
        self.target = 0.0  # ... as now believed: lowered by a refusal, then healing
        self.z = 3.0  # sigmas of margin: P(a window is above target) is about 0.00135
        self.growth = 0.5  # a window adds at most this share of the runs in flight
        self.window_s = 1.0
        self.first = 1  # runs admitted before there is a measure
        self.clock: Callable[[], float] = time.monotonic
        self.sleep = asyncio.sleep
        self.mean = 0.0  # p: calls per second of one run
        self.variance = 0.0  # s^2: variance of the rate of one run
        self.seen = 0  # windows measured with runs in flight
        self.credit = 0  # runs that may start now
        self.budget = 0  # runs this window may still add
        self.windows = self.above = 0  # windows measured, and those above the target
        self.rate_sum = self.rate_max = 0.0
        self._last_calls = 0
        self._last_t = 0.0
        self._run_seconds = 0.0  # in-flight time of the runs since the last window
        self._cut_at = -1  # window of the last refusal cut
        self._warned = False
        self._ticker: asyncio.Task[None] | None = None

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        super().validate_params(params)
        self.configured = self.target = float(_positive(params, "target", None))
        if "sigmas" in params and "epsilon" in params:
            raise ValueError("admission.params: give sigmas or epsilon, not both")
        if "epsilon" in params:
            epsilon = float(_positive(params, "epsilon", None))
            if not 1e-12 <= epsilon < 0.5:
                raise ValueError("admission.params.epsilon must be a number from 1e-12 to below 0.5")
            self.z = NormalDist().inv_cdf(1 - epsilon)
        else:
            self.z = float(params.get("sigmas", self.z))
            if isinstance(params.get("sigmas"), bool) or not math.isfinite(self.z) or self.z < 0:
                raise ValueError("admission.params.sigmas must be a finite number >= 0")  # 0: the paced case
        self.growth = float(_positive(params, "growth", self.growth))
        self.window_s = float(_positive(params, "window_s", self.window_s))
        self.first = int(_positive(params, "start", self.first, integer=True))

    def start(self, ceiling: int, calls: Callable[[], int]) -> None:
        super().start(ceiling, calls)
        self.credit = self.budget = min(self.first, self.ceiling)

    @property
    def deviation(self) -> float:
        return math.sqrt(self.variance)

    def observe(self, per_run: float, runs: float) -> None:
        """One window measured: ``per_run`` calls per second per run, over ``runs`` runs on average."""
        if runs > 0:
            weight = max(1 / (self.seen + 1), _WEIGHT)
            dev = per_run - self.mean
            self.mean += weight * dev
            # What the window saw is the mean of `runs` runs, so its variance is s^2 / runs.
            self.variance = (1 - weight) * (self.variance + weight * dev * dev * runs)
            self.seen += 1
        self.target += (self.configured - self.target) * _WEIGHT  # a cut heals toward the configured target
        self.budget = max(1, math.ceil(self.growth * self.in_flight))
        self.decide()

    def load(self, runs: int) -> float:
        """The rate ``runs`` runs are expected to send, with the margin of ``z`` sigmas."""
        return self.mean * runs + self.z * self.deviation * math.sqrt(runs)

    def decide(self) -> None:
        """Set how many runs may start now."""
        m = self.in_flight
        cap = self.ceiling - m
        if self.seen < _WARMUP or self.mean <= 0:
            # No measure to go on (still warming up, or the meter reads nothing): do not grow.
            if self.seen >= _WARMUP and m > 0 and not self._warned:
                self._warned = True
                logger.error("admission: no model call was counted, so the plugin cannot measure; it does not grow")
            self.credit = max(0, min(self.first - m, cap))
            return
        k = 0
        while k < min(cap, self.budget) and self.load(m + k + 1) <= self.target:
            k += 1
        self.credit = max(k, 1) if m == 0 else k  # with nothing running, always one: never a stall

    def room(self) -> int:
        return self.credit

    def on_start(self) -> None:
        self._touch(self.in_flight - 1)
        self.credit -= 1
        self.budget -= 1
        if self._ticker is None or self._ticker.done():
            self._last_calls, self._last_t = self.calls(), self.clock()
            self._run_seconds = 0.0
            self._ticker = asyncio.get_running_loop().create_task(self._tick())

    def on_outcome(self, status: str, error: str) -> None:
        self._touch(self.in_flight + 1)
        if status == "error" and is_gateway_refused_text(error) and self._cut_at != self.seen and self.mean > 0:
            self._cut_at = self.seen  # runs in flight together are refused together: one cut per window
            # The load that run was part of: this endpoint takes no more than that, and room for one run at least.
            self.target = max(min(self.target, self.mean * (self.in_flight + 1)), self.mean + self.z * self.deviation)
            logger.warning("admission: a gateway refused a call; the rate target is now %.2f calls/s", self.target)
        self.decide()
        if self.in_flight == 0 and self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
            logger.info("admission: %s", self.summary())

    def summary(self) -> str:
        """How the target was used: low use with a high margin says the margin (sigmas) or window is too cautious."""
        if not self.windows:
            return "no window measured"
        mean_rate = self.rate_sum / self.windows
        return (
            f"{self.windows} windows, mean {mean_rate:.1f} calls/s ({mean_rate / self.configured:.0%} of the target "
            f"{self.configured:.1f}), highest {self.rate_max:.1f}, {self.above / self.windows:.1%} of windows above it"
        )

    def _touch(self, runs: int) -> None:
        """Add the run-seconds of the interval since the last change, when ``runs`` runs were in flight."""
        now = self.clock()
        if self._ticker is not None:
            self._run_seconds += runs * max(0.0, now - self._last_t)
        self._last_t = now

    async def _tick(self) -> None:
        cond = self._changed
        assert cond is not None
        while True:
            await self.sleep(self.window_s)
            try:
                async with cond:
                    self._touch(self.in_flight)
                    calls = self.calls()
                    seconds, self._run_seconds = self._run_seconds, 0.0
                    rate = (calls - self._last_calls) / self.window_s
                    self.windows += 1
                    self.rate_sum += rate
                    self.rate_max = max(self.rate_max, rate)
                    self.above += rate > self.configured
                    if seconds > 0:
                        self.observe((calls - self._last_calls) / seconds, seconds / self.window_s)
                    self._last_calls = calls
                    self.wake()
            except Exception:
                logger.exception("admission: a window could not be measured")
