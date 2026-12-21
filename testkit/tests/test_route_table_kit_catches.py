#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The route_table kit is mutation-tested: each broken table turns its named invariant red; the real one passes."""

from __future__ import annotations

import hashlib

import pytest
from mas.library.standard.plugins.routing.route_table import Routes, StandardRouteTable
from mas.testkit.contracts.route_table import INVARIANTS, RouteTableConformance, RouteTableSubject, run_invariants


class TestStandardTable(RouteTableConformance):
    plugin_class = StandardRouteTable


def _red(cls: type) -> set[str]:
    report = run_invariants(RouteTableSubject(lambda: cls, cls.__name__))
    return {row[0] for row in report if row[2] in ("fail", "error")}


class _Mutant(StandardRouteTable):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        return super().build(listings, required)


class BadSchema(_Mutant):
    PARAMS_SCHEMA = {"type": "object", "examples": [{}]}


class ReadsListingsAtResolve(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        listings = list(listings)
        index = super().build(listings, required)
        real = index.resolve
        index.resolve = lambda kind, name: (sum(len(tuple(item.names)) for item in listings), real(kind, name))[1]  # type: ignore[method-assign]
        return index


class HashOrder(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        index = super().build(listings, required)
        real = index.resolve
        index.resolve = lambda kind, name: tuple(sorted(real(kind, name), key=lambda r: hash(r.provider) % 7))  # type: ignore[method-assign]
        return index


class FirstWinsOnTie(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        seen: set[tuple[str, str, int | None]] = set()
        kept = []
        for item in listings:
            key = (item.kind, ",".join(item.names), item.priority)
            if item.priority is not None and key in seen:
                continue
            seen.add(key)
            kept.append(item)
        return super().build(kept, required)


class DiscoveredFirst(_Mutant):
    def __init__(self, priorities=None):  # noqa: ANN001, ANN204
        super().__init__({"explicit": 50, "discovered": 100, **(priorities or {})})


class AlwaysUnclaimed(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        from mas.runtime.contracts.route_table import Unclaimed

        index = super().build(listings, required)
        if index.resolve("tool", "ghost") == ():
            raise Unclaimed("tool", ["ghost"])
        return index


class ConstantVersion(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        index = super().build(listings, required)
        index._version = "0" * 64
        return index


class TimeInVersion(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        listings = list(listings)
        index = super().build(listings, required)
        index._version = hashlib.sha256((index.version + str([i.fetched_at for i in listings])).encode()).hexdigest()
        return index


class NoWildcardFallback(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        index = super().build(listings, required)
        exact = {k: v for k, v in index._by_name.items()}
        index.resolve = lambda kind, name: exact.get((kind, name), ())  # type: ignore[method-assign]
        return index


class WildcardListedAsName(_Mutant):
    def build(self, listings, required=()):  # noqa: ANN001, ANN201
        index = super().build(listings, required)
        real = index.names
        index.names = lambda kind: (*real(kind), "*") if index._wild.get(kind) else real(kind)  # type: ignore[method-assign]
        return index


@pytest.mark.parametrize(
    ("mutant", "inv_id"),
    [
        (BadSchema, "RT-01"),
        (ReadsListingsAtResolve, "RT-02"),
        (HashOrder, "RT-03"),
        (FirstWinsOnTie, "RT-04"),
        (DiscoveredFirst, "RT-05"),
        (AlwaysUnclaimed, "RT-06"),
        (ConstantVersion, "RT-07"),
        (TimeInVersion, "RT-07"),
        (NoWildcardFallback, "RT-08"),
        (WildcardListedAsName, "RT-08"),
    ],
)
def test_a_broken_table_turns_its_invariant_red(mutant: type, inv_id: str) -> None:
    assert inv_id in _red(mutant)


def test_every_invariant_has_a_mutant() -> None:
    assert set(INVARIANTS) == {f"RT-{i:02d}" for i in range(1, 9)}


def test_the_index_is_the_one_the_plugin_builds() -> None:
    assert isinstance(StandardRouteTable().build([]), Routes)
