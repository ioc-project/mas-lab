#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The provider_directory kit is mutation-tested: each broken directory turns its named invariant red."""

from __future__ import annotations

from dataclasses import replace

import pytest
from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory
from mas.testkit.contracts.provider_directory import (
    INVARIANTS,
    ProviderDirectoryConformance,
    ProviderDirectorySubject,
    run_invariants,
)


class TestStandardDirectory(ProviderDirectoryConformance):
    plugin_class = StandardProviderDirectory


def _red(cls: type) -> set[str]:
    report = run_invariants(ProviderDirectorySubject(lambda: cls, cls.__name__))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class BadSchema(StandardProviderDirectory):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


class RestoreRescans(StandardProviderDirectory):
    def restore(self, blob):  # noqa: ANN001, ANN201
        super().restore(blob)
        for scan in self._scanners.values():
            import asyncio

            asyncio.run(scan())


class FailureEmptiesListing(StandardProviderDirectory):
    def _failed(self, key, item, failure):  # noqa: ANN001, ANN201
        self._current[key] = replace(item, names=(), ok=False, error=str(failure))
        return None


class TtlFromWallTime(StandardProviderDirectory):
    def due(self):  # noqa: ANN201
        import time

        return any(i.ttl_s is not None and time.time() - i.fetched_at > i.ttl_s for i in self._current.values())


class NoTimeout(StandardProviderDirectory):
    async def _scan(self, key):  # noqa: ANN001, ANN201
        self.timeout_s = 3600
        return await super()._scan(key)


class ReadScans(StandardProviderDirectory):
    def listings(self, kind=None):  # noqa: ANN001, ANN201
        import asyncio

        for key in list(self._current):
            if key[0] in self._scanners:
                asyncio.run(self._scanners[key[0]]())
        return super().listings(kind)


class UnsupportedFails(StandardProviderDirectory):
    async def _scan(self, key):  # noqa: ANN001, ANN201
        from mas.runtime.contracts.provider_directory import DiscoveryFailed

        result = await super()._scan(key)
        item = self._current[key]
        if "*" in item.names:
            self._current[key] = replace(item, ok=False)
        return result or None if result is None else DiscoveryFailed(key[0], "x")


class ProviderOrder(StandardProviderDirectory):
    async def _scan(self, key):  # noqa: ANN001, ANN201
        result = await super()._scan(key)
        item = self._current[key]
        self._current[key] = replace(item, names=tuple(reversed(item.names)) if item.source == "scan" else item.names)
        return result


class TimerAlwaysOn(StandardProviderDirectory):
    def due(self):  # noqa: ANN201
        return super().due() or self.refresh_s is None and self._now() - self._ticked > 100


class TimerNeverRestarts(StandardProviderDirectory):
    async def refresh(self, kind=None):  # noqa: ANN001, ANN201
        result = await super().refresh(kind)
        self._ticked = 0.0
        return result


class ProbeScans(StandardProviderDirectory):
    async def probe(self, kind=None):  # noqa: ANN001, ANN201
        out = await super().probe(kind)
        await self.refresh(kind)
        return out


class ProbeForgetsNames(StandardProviderDirectory):
    async def probe(self, kind=None):  # noqa: ANN001, ANN201
        out = await super().probe(kind)
        for key, item in list(self._current.items()):
            if not item.ok:
                self._current[key] = replace(item, names=())
        return out


class ProbeNeverRecovers(StandardProviderDirectory):
    async def probe(self, kind=None):  # noqa: ANN001, ANN201
        before = {k: i.ok for k, i in self._current.items()}
        out = await super().probe(kind)
        for key, item in list(self._current.items()):
            if before[key] is False:
                self._current[key] = replace(item, ok=False)
        return out


class ProbeRaises(StandardProviderDirectory):
    async def probe(self, kind=None):  # noqa: ANN001, ANN201
        out = await super().probe(kind)
        if not all(out.values()):
            raise RuntimeError("a provider is down")
        return out


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (BadSchema, "PD-01"),
        (RestoreRescans, "PD-02"),
        (FailureEmptiesListing, "PD-03"),
        (TtlFromWallTime, "PD-04"),
        (NoTimeout, "PD-05"),
        (ReadScans, "PD-06"),
        (UnsupportedFails, "PD-07"),
        (ProviderOrder, "PD-08"),
        (TimerAlwaysOn, "PD-09"),
        (TimerNeverRestarts, "PD-09"),
        (ProbeScans, "PD-10"),
        (ProbeForgetsNames, "PD-10"),
        (ProbeNeverRecovers, "PD-10"),
        (ProbeRaises, "PD-10"),
    ],
)
def test_a_broken_directory_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant() -> None:
    assert set(INVARIANTS) == {f"PD-{i:02d}" for i in range(1, 11)}
