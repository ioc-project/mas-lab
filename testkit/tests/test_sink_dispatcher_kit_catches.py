#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The sink dispatcher kit is mutation-tested: each broken dispatcher turns its named invariant red."""

from __future__ import annotations

from dataclasses import replace

import pytest
from mas.library.standard.plugins.observability.sink_set import SinkSet
from mas.testkit.contracts.sink_dispatcher import (
    INVARIANTS,
    SinkDispatcherConformance,
    SinkDispatcherSubject,
    run_invariants,
)


class TestSinkSet(SinkDispatcherConformance):
    plugin_class = SinkSet


class NoIsolation(SinkSet):
    """A sink that raises is not caught."""

    def _deliver(self, lane, item):
        lane.on(item)
        lane.stats.delivered += 1


class NoTimeout(SinkSet):
    """timeout_s is read and never enforced."""

    def __init__(self, **params):
        super().__init__(**{**params, "timeout_s": None})


class Unbounded(SinkSet):
    """The queue has no bound."""

    def __init__(self, **params):
        super().__init__(**{**params, "capacity": 10**9})


class SilentDrops(SinkSet):
    """It drops, and the counter says nothing."""

    def stats(self):
        return {name: replace(v, dropped=0) for name, v in super().stats().items()}


class Reordering(SinkSet):
    """The newest item jumps the queue."""

    def _enqueue(self, lane, item):
        ok = super()._enqueue(lane, item)
        with lane.cond:
            lane.items.rotate(1)
        return ok


class CloseWithoutDraining(SinkSet):
    def close(self):
        pass


MUTANTS = [
    (NoIsolation, "OB-18"),
    (NoTimeout, "OB-18"),
    (Unbounded, "OB-19"),
    (SilentDrops, "OB-20"),
    (Reordering, "OB-21"),
    (CloseWithoutDraining, "OB-22"),
]
# A mutant may turn red the invariants that cannot hold when its own one is broken.
COLLATERAL: dict[type, set[str]] = {
    Reordering: {"OB-18", "OB-19", "OB-20", "OB-22"},  # every check reads what a sink saw, in order
    CloseWithoutDraining: {"OB-18", "OB-19", "OB-20", "OB-21"},  # they read a sink's items after close()
    Unbounded: {"OB-20"},  # the drops it should count never happen
}


def verdicts(cls: type) -> dict[str, str]:
    return {row[0]: row[2] for row in run_invariants(SinkDispatcherSubject(cls, cls.__name__))}


def test_the_standard_dispatcher_holds_its_contract() -> None:
    assert verdicts(SinkSet) == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_a_broken_dispatcher_is_caught(cls: type, inv_id: str) -> None:
    found = verdicts(cls)
    assert found[inv_id] in ("fail", "error")
    red = {i for i, v in found.items() if v in ("fail", "error") and i != inv_id}
    assert red <= COLLATERAL.get(cls, set()), f"the mutant turns {sorted(red)} red too"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)
