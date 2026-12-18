#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The admission kit is mutation-tested: each broken plugin turns its named invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import pytest
from kit_rows import OUTSIDE, one_row
from mas.lab.benchmark.execution.roles import reject_unknown_keys
from mas.runtime.registry import get_registry
from mas.testkit.contracts import admission as contract
from mas.testkit.contracts.admission import (
    INVARIANTS,
    AdmissionConformance,
    AdmissionSubject,
    run_invariants,
)


class _Slot:
    def report(self, status: str, error: str = "") -> None:
        self.status, self.error = status, error


class Good:
    """Admits at most ``ceiling`` runs (and ``limit`` when given); every leaving run wakes every waiting one."""

    plugin_id = "good"
    PARAMS = frozenset({"limit"})
    EXPOSES_IN_FLIGHT = True

    def __init__(self) -> None:
        self.ceiling = 1
        self.limit: int | None = None
        self._st = {"n": 0}
        self._cond: asyncio.Condition | None = None

    @property
    def in_flight(self) -> int:
        return self._st["n"]

    def validate_params(self, params: dict[str, Any]) -> None:
        params = params or {}
        reject_unknown_keys(params, set(self.PARAMS), plugin_id=self.plugin_id)
        if "limit" in params:
            value = params["limit"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError("limit must be an integer >= 1")
            self.limit = value

    def start(self, ceiling: int, calls) -> None:
        self.ceiling = max(1, int(ceiling))
        self._st = {"n": 0}
        self._cond = asyncio.Condition()

    def room(self) -> int:
        return min(self.ceiling, self.limit or self.ceiling) - self._st["n"]

    @asynccontextmanager
    async def slot(self):
        cond = self._cond
        async with cond:
            await cond.wait_for(lambda: self.room() > 0)
            self._st["n"] += 1
        slot = _Slot()
        try:
            yield slot
        finally:
            async with cond:
                self._st["n"] -= 1
                cond.notify_all()


class LaxUnknown(Good):
    def validate_params(self, params):
        return super().validate_params({k: v for k, v in (params or {}).items() if k in self.PARAMS})


class LaxNumbers(Good):
    def validate_params(self, params):
        reject_unknown_keys(params or {}, set(self.PARAMS), plugin_id=self.plugin_id)
        if "limit" in (params or {}):
            self.limit = params["limit"]


class NoCeiling(Good):
    def room(self) -> int:
        return 1_000_000


class OffByOne(Good):
    def room(self) -> int:
        return super().room() + 1


class NeverWakes(Good):
    @asynccontextmanager
    async def slot(self):
        cond = self._cond
        async with cond:
            while self.room() <= 0:
                await asyncio.wait_for(cond.wait(), 3600)  # woken by nobody
            self._st["n"] += 1
        slot = _Slot()
        try:
            yield slot
        finally:
            async with cond:
                self._st["n"] -= 1


class StallsAfterRefusal(Good):
    refused = False

    @asynccontextmanager
    async def slot(self):
        async with super().slot() as slot:
            yield slot
        if getattr(slot, "error", "").find("gateway refused") >= 0:
            self.ceiling = 0  # never admits again

    def room(self) -> int:
        return -1 if self.ceiling == 0 else super().room()


class LeaksOnRaise(Good):
    @asynccontextmanager
    async def slot(self):
        cond = self._cond
        async with cond:
            await cond.wait_for(lambda: self.room() > 0)
            self._st["n"] += 1
        slot = _Slot()
        yield slot  # no finally: a body that raises keeps its place
        async with cond:
            self._st["n"] -= 1
            cond.notify_all()


class Swallows(Good):
    @asynccontextmanager
    async def slot(self):
        try:
            async with super().slot() as slot:
                yield slot
        except Exception:
            pass


class ReservesWhileWaiting(Good):
    @asynccontextmanager
    async def slot(self):
        cond = self._cond
        async with cond:
            self._st["n"] += 1  # the place is taken before it is free: a cancelled waiter keeps it
            await cond.wait_for(lambda: self._st["n"] <= min(self.ceiling, self.limit or self.ceiling))
        slot = _Slot()
        try:
            yield slot
        finally:
            async with cond:
                self._st["n"] -= 1
                cond.notify_all()


class HandsPlaceToCancelled(Good):
    """Hands the place of a leaving run straight to the first waiter, which may have been cancelled meanwhile."""

    def start(self, ceiling: int, calls) -> None:
        super().start(ceiling, calls)
        self._queue: list[asyncio.Future] = []

    @asynccontextmanager
    async def slot(self):
        if self._st["n"] < self.ceiling and not self._queue:
            self._st["n"] += 1
        else:
            fut = asyncio.get_running_loop().create_future()
            self._queue.append(fut)
            await fut  # the place was handed over: the count did not move
        slot = _Slot()
        try:
            yield slot
        finally:
            if self._queue:
                self._queue.pop(0).set_result(None)  # a cancelled waiter's place is lost here
            else:
                self._st["n"] -= 1


class _Strict(_Slot):
    def report(self, status: str, error: str = "") -> None:
        if status not in ("ok", "error", "cached", "cancelled") or len(error) > 1000 or "\x00" in error:
            raise ValueError("unexpected outcome")
        super().report(status, error)


class CrashesOnOutcome(Good):
    @asynccontextmanager
    async def slot(self):
        async with super().slot() as slot:
            yield _Strict()
            del slot


class _Once(_Slot):
    done = False

    def report(self, status: str, error: str = "") -> None:
        if self.done:
            raise RuntimeError("already reported")
        self.done = True
        super().report(status, error)


class ReportsOnce(Good):
    @asynccontextmanager
    async def slot(self):
        async with super().slot():
            yield _Once()


class IgnoresRestart(Good):
    def start(self, ceiling: int, calls) -> None:
        if self._cond is None:
            super().start(ceiling, calls)


class ZeroStalls(Good):
    def start(self, ceiling: int, calls) -> None:
        super().start(ceiling, calls)
        self.ceiling = int(ceiling)


class Clogs(Good):
    @asynccontextmanager
    async def slot(self):
        cond = self._cond
        async with cond:
            await cond.wait_for(lambda: self.room() > 0)
            await asyncio.sleep(0.02)  # decides while holding the lock
            self._st["n"] += 1
        slot = _Slot()
        try:
            yield slot
        finally:
            async with cond:
                self._st["n"] -= 1
                cond.notify_all()


class SharesState(Good):
    shared = {"n": 0}

    def start(self, ceiling: int, calls) -> None:
        super().start(ceiling, calls)
        self._st = SharesState.shared


class NoSettingsNoCount(Good):
    """Declares neither a setting nor an in_flight count (and has neither)."""

    PARAMS = frozenset()
    EXPOSES_IN_FLIGHT = False

    def validate_params(self, params: dict[str, Any]) -> None:
        reject_unknown_keys(params or {}, set(), plugin_id=self.plugin_id)

    def room(self) -> int:
        return self.ceiling - self._st["n"]


class DeclaresInFlightWithoutIt(NoSettingsNoCount):
    EXPOSES_IN_FLIGHT = True

    def __getattribute__(self, name: str) -> Any:
        if name == "in_flight":
            raise AttributeError(name)
        return super().__getattribute__(name)


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(AdmissionSubject(cls, cls.__name__), [inv_id]))[2]


MUTANTS = [
    (LaxUnknown, "AD-01"),
    (LaxNumbers, "AD-02"),
    (NoCeiling, "AD-03"),
    (OffByOne, "AD-03"),
    (NeverWakes, "AD-04"),
    (StallsAfterRefusal, "AD-05"),
    (LeaksOnRaise, "AD-06"),
    (Swallows, "AD-06"),
    (ReservesWhileWaiting, "AD-07"),
    (HandsPlaceToCancelled, "AD-07"),
    (CrashesOnOutcome, "AD-08"),
    (ReportsOnce, "AD-08"),
    (IgnoresRestart, "AD-09"),
    (ZeroStalls, "AD-10"),
    (Clogs, "AD-11"),
    (SharesState, "AD-12"),
    (DeclaresInFlightWithoutIt, "AD-09"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


# A mutant that is caught by running out of time is caught at a third of the kit's limits: it never admits the run
# it holds back, and Clogs takes longer than the limit of a large plan (see the test below them). The check of a good
# plugin keeps the limits whole.
SLOW = {
    (NeverWakes, "AD-04"),
    (StallsAfterRefusal, "AD-05"),
    (LeaksOnRaise, "AD-06"),
    (ReservesWhileWaiting, "AD-07"),
    (ZeroStalls, "AD-10"),
    (Clogs, "AD-11"),
    (SharesState, "AD-12"),
}


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if (cls, inv_id) in SLOW:
        monkeypatch.setattr(contract, "WAIT_S", contract.WAIT_S / 3)
        monkeypatch.setattr(contract, "SCALE_S", contract.SCALE_S / 3)
    assert verdict(cls, inv_id) in ("fail", "error")


def test_the_slow_mutants_exceed_the_limits_of_the_kit() -> None:
    # NeverWakes never admits the waiting run, at any limit; Clogs decides 1500 times for 0.02 s each under its lock
    assert contract.SCALE_S < 1500 * 0.02, "the limit of a large plan no longer catches a plugin that clogs"


def test_a_plugin_without_settings_or_count_is_outside_their_invariants() -> None:
    assert {i: verdict(NoSettingsNoCount, i) for i in ("AD-02", "AD-09")} == {"AD-02": OUTSIDE, "AD-09": OUTSIDE}
    others = [i for i in INVARIANTS if i not in ("AD-02", "AD-09")]
    assert {i: verdict(NoSettingsNoCount, i) for i in others} == dict.fromkeys(others, "ok")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(AdmissionConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "admission")


def test_the_lab_ships_admission_plugins() -> None:
    assert {"fixed", "gauss"} <= set(_registered())
