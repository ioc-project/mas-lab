#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The admission conformance kit.

An admission plugin decides when a run of an experiment may start: ``start(ceiling, calls)`` gives it the most runs
the experiment allows at once and a meter of the model calls started so far, and ``slot()`` is an async context
manager that waits until the run may start, frees its place when the run leaves, and takes the outcome of the run
(``report(status, error)``). It holds only the start of a run, never a model call. The host trusts it with every run
of the experiment: one that lets in more than the ceiling overloads the endpoint, one that loses a wake-up or keeps
the place of a run that failed or was cancelled stalls the experiment for ever, and one that raises on an outcome
it did not expect takes a finished run down with it.

Run it from the command line, ``mas-ctl verify --plugin admission gauss``, or in pytest::

    class TestMyAdmission(AdmissionConformance):
        plugin_class = MyAdmission
        params = {"target": 10}
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

WAIT_S = 3.0
"""Seconds a run may wait for a place that is free (or that a leaving run has just freed)."""

SCALE_S = 15.0
"""Seconds the runs of a large plan have to get through the plugin."""

REFUSED = "LLM request failed: HTTP 403 (model 'm' at h): 403 Forbidden. The call was gateway refused (a gateway)."

#: Params a plugin that requires some is probed with when the caller gives none.
PROBES: tuple[dict[str, Any], ...] = ({}, {"target": 100.0})


@dataclass
class AdmissionSubject:
    make: Callable[[], Any]
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    """Params the plugin is configured with (``validate_params`` is called with them, as the host does)."""

    def bare(self, params: dict[str, Any] | None = None) -> Any:
        """A new plugin, configured but not started."""
        p = self.make()
        p.validate_params(dict(self.params if params is None else params))
        return p

    def admission(self, ceiling: int = 4, calls: Callable[[], int] | None = None) -> Any:
        """A new plugin, configured and started. Call it inside the running loop: the gate binds to it."""
        p = self.bare()
        p.start(ceiling, calls or (lambda: 0))
        return p


def declared(s: AdmissionSubject) -> set[str]:
    """The optional features the admission class declares: its settings (``PARAMS``), the ``in_flight`` count."""
    out = set()
    if getattr(s.make, "PARAMS", None):
        out.add("params")
    if getattr(s.make, "EXPOSES_IN_FLIGHT", False):
        out.add("in_flight")
    return out


def subject_for(cls: type, plugin_name: str, params: dict) -> AdmissionSubject:
    """The subject of a registered plugin: with the params given, else the first of ``PROBES`` it accepts."""
    if params:
        return AdmissionSubject(cls, plugin_name, dict(params))
    for probe in PROBES:
        try:
            cls().validate_params(dict(probe))
        except ValueError:
            continue
        return AdmissionSubject(cls, plugin_name, dict(probe))
    return AdmissionSubject(cls, plugin_name, {})


def _drive(coro: Coroutine[Any, Any, Any], what: str, limit: float = WAIT_S) -> Any:
    async def bounded() -> Any:
        try:
            return await asyncio.wait_for(coro, limit)
        except asyncio.TimeoutError:
            raise AssertionError(f"{what}: a run waited more than {limit:g}s and was never admitted") from None

    return asyncio.run(bounded())


async def _batch(
    p: Any, n: int, outcomes: tuple[tuple[str, str], ...] = (("ok", ""),), hold: float = 0.001
) -> tuple[int, int]:
    """``n`` runs at once; returns the most that were in their body together and how many finished."""
    live = peak = done = 0

    async def one(i: int) -> None:
        nonlocal live, peak, done
        async with p.slot() as slot:
            live += 1
            peak = max(peak, live)
            try:
                await asyncio.sleep(hold * (i % 3))
            finally:
                live -= 1
            slot.report(*outcomes[i % len(outcomes)])
        done += 1

    await asyncio.gather(*(one(i) for i in range(n)))
    return peak, done


async def _lone(p: Any, status: str = "ok", error: str = "") -> None:
    async with p.slot() as slot:
        slot.report(status, error)


@invariant("AD-01", "Params it does not take are refused with a ValueError when it is configured.")
def _unknown_params(s: AdmissionSubject) -> None:
    p = s.make()
    try:
        p.validate_params({**s.params, "no_such_param_zz": 1})
    except ValueError:
        return
    except Exception as exc:
        raise AssertionError(f"an unknown param raised {type(exc).__name__}, not ValueError") from exc
    raise AssertionError("an unknown param was accepted")


@invariant(
    "AD-02",
    "A senseless value for a param it takes (nan, infinity, a negative, a boolean, text) is refused with a ValueError.",
)
def _senseless_params(s: AdmissionSubject) -> None:
    names = sorted(s.make.PARAMS)
    bad = (math.nan, math.inf, -1.0, -1, True, "x")
    for name in names:
        for value in bad:
            try:
                s.make().validate_params({**s.params, name: value})
            except ValueError:
                continue
            except Exception as exc:
                raise AssertionError(f"{name}={value!r} raised {type(exc).__name__}, not ValueError") from exc
            raise AssertionError(f"{name}={value!r} was accepted")


@invariant("AD-03", "Never more runs in their body together than the ceiling it was started with.")
def _ceiling(s: AdmissionSubject) -> None:
    async def go(ceiling: int) -> None:
        peak, done = await _batch(s.admission(ceiling), ceiling * 3 + 2)
        assert done == ceiling * 3 + 2, f"ceiling {ceiling}: {done} of {ceiling * 3 + 2} runs finished"
        assert peak <= ceiling, f"ceiling {ceiling}: {peak} runs were in their body together"

    for ceiling in (1, 2, 5):
        _drive(go(ceiling), f"ceiling {ceiling}")


@invariant(
    "AD-04",
    "Every waiting run is admitted once places are free, however the runs before it ended (no lost wake-up).",
)
def _no_lost_wakeup(s: AdmissionSubject) -> None:
    outcomes = (("ok", ""), ("error", REFUSED), ("error", "boom"), ("cached", ""), ("cancelled", ""))

    async def go(ceiling: int) -> None:
        p = s.admission(ceiling)
        done = 0
        tasks = []

        async def one(i: int) -> None:
            nonlocal done
            async with p.slot() as slot:
                await asyncio.sleep(0.0005 * (i % 4))
                slot.report(*outcomes[i % len(outcomes)])
            done += 1

        for i in range(30):
            tasks.append(asyncio.create_task(one(i)))
            if i % 5 == 4:
                await asyncio.sleep(0.002)  # runs arrive while others leave
        await asyncio.gather(*tasks)
        assert done == 30, f"{done} of 30 runs finished"

    for ceiling in (1, 3, 8):
        _drive(go(ceiling), f"ceiling {ceiling}", WAIT_S * 3)


@invariant(
    "AD-05",
    "With nothing in flight a run is admitted at once, whatever outcomes the runs before it reported (a refusal "
    "included): the experiment never stalls.",
)
def _never_stalls(s: AdmissionSubject) -> None:
    history = (("ok", ""), ("error", REFUSED), ("error", "boom"), ("cancelled", ""), ("error", REFUSED))

    async def go() -> None:
        p = s.admission(4)
        for _ in range(3):
            for status, error in history:
                await asyncio.wait_for(_lone(p, status, error), WAIT_S)
            both = [asyncio.create_task(_lone(p, "error", REFUSED)) for _ in range(2)]
            await asyncio.wait_for(asyncio.gather(*both), WAIT_S)
            await asyncio.wait_for(_lone(p), WAIT_S)

    _drive(go(), "a lone run after a history of outcomes", WAIT_S * 20)


@invariant("AD-06", "A run whose body raises, or is cancelled, frees its place, and the exception reaches the caller.")
def _slot_released(s: AdmissionSubject) -> None:
    async def go() -> None:
        p = s.admission(1)
        try:
            async with p.slot():
                raise ValueError("boom-7")
        except ValueError as exc:
            assert str(exc) == "boom-7", f"the exception came back changed: {exc!r}"
        else:
            raise AssertionError("the exception of the body was swallowed")
        await asyncio.wait_for(_lone(p), WAIT_S)
        entered = asyncio.Event()

        async def held() -> None:
            async with p.slot():
                entered.set()
                await asyncio.sleep(60)

        task = asyncio.create_task(held())
        await asyncio.wait_for(entered.wait(), WAIT_S)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(_lone(p), WAIT_S)
        if "in_flight" in declared(s):
            assert p.in_flight == 0, f"{p.in_flight} places are still taken"

    _drive(go(), "after a run that raised or was cancelled", WAIT_S * 4)


@invariant("AD-07", "A run cancelled while it waits takes no place and does not use up a wake-up another run needs.")
def _cancelled_waiter(s: AdmissionSubject) -> None:
    async def go(ticks: int) -> None:
        p = s.admission(1)
        release = asyncio.Event()
        entered = asyncio.Event()

        async def holder() -> None:
            async with p.slot():
                entered.set()
                await release.wait()

        first = asyncio.create_task(holder())
        await asyncio.wait_for(entered.wait(), WAIT_S)
        waiting = asyncio.create_task(_lone(p))
        behind = asyncio.create_task(_lone(p))
        await asyncio.sleep(0.02)
        release.set()
        for _ in range(ticks):
            await asyncio.sleep(0)
        waiting.cancel()
        await asyncio.wait_for(asyncio.gather(first, behind), WAIT_S)
        await asyncio.gather(waiting, return_exceptions=True)
        await asyncio.wait_for(_lone(p), WAIT_S)
        if "in_flight" in declared(s):
            assert p.in_flight == 0, f"{p.in_flight} places are still taken"

    for ticks in range(8):
        _drive(go(ticks), f"a waiting run cancelled {ticks} step(s) after the place was freed", WAIT_S * 3)


@invariant(
    "AD-08",
    "Any outcome a run reports (any status, any text, twice, or none) leaves it working: the run ends cleanly and "
    "the next one is admitted.",
)
def _outcomes(s: AdmissionSubject) -> None:
    statuses = ("ok", "error", "cached", "cancelled", "", "weird", "x" * 5000)
    errors = ("", REFUSED, "gateway refused", "é日本 \x00 \n\t", "x" * 100_000, "HTTP 429 retry-after: 1e999")

    async def go() -> None:
        p = s.admission(2)
        for status in statuses:
            for error in errors:
                await asyncio.wait_for(_lone(p, status, error), WAIT_S)
        async with p.slot() as slot:  # twice
            slot.report("error", REFUSED)
            slot.report("ok")
        async with p.slot():  # never
            pass
        async with p.slot() as slot:  # status only
            slot.report("error")
        peak, done = await _batch(p, 9, tuple((st, er) for st in statuses[:4] for er in errors[:3]))
        assert done == 9 and peak <= 2, f"a batch of 9 after them: {done} finished, {peak} together"

    _drive(go(), "after an unexpected outcome", WAIT_S * 10)


@invariant(
    "AD-09",
    "When the runs have left, no place is taken, and started again with another ceiling it honours the new one.",
)
def _restart(s: AdmissionSubject) -> None:
    async def go() -> None:
        p = s.admission(3)
        assert hasattr(p, "in_flight"), "it declares EXPOSES_IN_FLIGHT and has no in_flight"
        peak, done = await _batch(p, 9)
        assert done == 9 and peak <= 3, f"first batch: {done} finished, {peak} together"
        assert p.in_flight == 0, f"{p.in_flight} places are taken after the runs left"
        p.start(2, lambda: 0)
        assert p.in_flight == 0, "started again, places are still taken"
        peak, done = await _batch(p, 8)
        assert done == 8 and peak <= 2, f"second batch with ceiling 2: {done} finished, {peak} together"
        assert p.in_flight == 0, f"{p.in_flight} places are taken after the second batch"

    _drive(go(), "a second batch", WAIT_S * 4)


@invariant("AD-10", "A ceiling below one still lets the runs through, one at a time.")
def _small_ceiling(s: AdmissionSubject) -> None:
    async def go(ceiling: int) -> None:
        peak, done = await _batch(s.admission(ceiling), 4)
        assert done == 4, f"ceiling {ceiling}: {done} of 4 runs finished"
        assert peak <= 1, f"ceiling {ceiling}: {peak} runs were in their body together"

    for ceiling in (0, -3):
        _drive(go(ceiling), f"ceiling {ceiling}")


@invariant("AD-11", "A large plan gets through within a time limit, and never above the ceiling.")
def _scale(s: AdmissionSubject) -> None:
    async def go() -> None:
        peak, done = await _batch(s.admission(16), 1500, hold=0.0)
        assert done == 1500, f"{done} of 1500 runs finished"
        assert peak <= 16, f"{peak} runs were in their body together"

    _drive(go(), "a plan of 1500 runs", SCALE_S)


@invariant("AD-12", "Two plugins of one kind share nothing: places taken in one do not take places in the other.")
def _independent(s: AdmissionSubject) -> None:
    async def go() -> None:
        a, b = s.admission(1), s.admission(1)
        release = asyncio.Event()
        entered = asyncio.Event()

        async def holder() -> None:
            async with a.slot():
                entered.set()
                await release.wait()

        task = asyncio.create_task(holder())
        await asyncio.wait_for(entered.wait(), WAIT_S)
        await asyncio.wait_for(_lone(b), WAIT_S)
        release.set()
        await asyncio.wait_for(task, WAIT_S)

    _drive(go(), "a run of one plugin while another holds its only place", WAIT_S * 3)


def run_invariants(subject: AdmissionSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("admission", declared(subject)))


class AdmissionConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}

    def _subject(self) -> AdmissionSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return AdmissionSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("admission", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
