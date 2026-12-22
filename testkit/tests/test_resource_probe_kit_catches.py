#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The resource_probe kit is mutation-tested: each broken probe turns its named invariant red; real ones pass."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.resources.probe import ProcessResourceProbe
from mas.testkit.contracts.resource_probe import (
    INVARIANTS,
    FixedResourceProbe,
    ResourceProbeConformance,
    ResourceProbeSubject,
    run_invariants,
)

_NUMBERS = {"rss_peak_mb": 12.5, "cpu_s": 1.0}


class TestStandardProbe(ResourceProbeConformance):
    plugin_class = ProcessResourceProbe


class TestFixedProbe(ResourceProbeConformance):
    plugin_class = FixedResourceProbe


def _red(cls: type) -> set[str]:
    report = run_invariants(ResourceProbeSubject(lambda: cls, cls.__name__, {"numbers": _NUMBERS}))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class BadCapabilities(FixedResourceProbe):
    CAPABILITIES = {"memory": True, "cpu": 1}


class AcceptsAnyParam(FixedResourceProbe):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


class NegativeNumber(FixedResourceProbe):
    def usage(self):
        return {**self.numbers, "cpu_s": -1.0}


class InventsAName(FixedResourceProbe):
    def usage(self):
        return {**self.numbers, "swap_mb": 3.0}


class ReportsWhatItCannotRead(FixedResourceProbe):
    """Declares no children and reports them."""

    def usage(self):
        return {**self.numbers, "children_cpu_s": 0.0}


class PeakFalls(FixedResourceProbe):
    def __init__(self, numbers=None):
        super().__init__(numbers)
        self._reads = 0

    def usage(self):
        self._reads += 1
        return {k: v / self._reads for k, v in self.numbers.items()}


class SharesTheReading(FixedResourceProbe):
    def usage(self):
        return self.numbers


class MakesUpARecord(FixedResourceProbe):
    def sys_stats(self, agent_id="mas"):
        return {"kind": "sys_stats", "agent_id": agent_id, "ts": 1, "stats": {}}


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (BadCapabilities, "RP-01"),
        (AcceptsAnyParam, "RP-02"),
        (NegativeNumber, "RP-03"),
        (InventsAName, "RP-03"),
        (ReportsWhatItCannotRead, "RP-04"),
        (PeakFalls, "RP-05"),
        (SharesTheReading, "RP-06"),
        (MakesUpARecord, "RP-07"),
    ],
)
def test_a_broken_probe_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant() -> None:
    assert set(INVARIANTS) == {f"RP-{i:02d}" for i in range(1, 8)}
