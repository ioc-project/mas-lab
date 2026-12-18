#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The topology kit is mutation-tested: each broken shape turns its named invariant red; registered ones pass."""

from __future__ import annotations

import random

import pytest
from kit_rows import OUTSIDE, one_row
from mas.library.standard.lib.topology import Channel, Plan, Topology
from mas.runtime.registry import get_registry
from mas.testkit.contracts.topology import (
    INVARIANTS,
    REGISTERED,
    TopologyConformance,
    TopologySubject,
    run_invariants,
)


class Good(Topology):
    """A path in roster order."""

    kind = "good"
    allowed = frozenset({"directed"})

    def channels(self, agents, params):
        return [Channel(a, b, directed=params.get("directed", False)) for a, b in zip(agents, agents[1:], strict=False)]

    def entry(self, agents, params):
        return agents[0]


class Declares(Good):
    guarantees = ("connected", "tree", "symmetric", "degree<=2")


class ListClaims(Good):
    guarantees = ["connected"]


class UnknownClaim(Good):
    guarantees = ("connected", "shiny")


class TreeNotConnected(Good):
    guarantees = ("tree",)


class FalseClaim(Good):
    """Declares a property its channels do not have: a path is not a mesh of one-way links."""

    guarantees = ("connected", "linear")

    def channels(self, agents, params):
        return [Channel(a, b) for i, a in enumerate(agents) for b in agents[i + 1 :]]


class Ghost(Good):
    def channels(self, agents, params):
        return [*super().channels(agents, params), Channel(agents[0], "ghost")]


class GroupGhost(Good):
    def groups(self, agents, params):
        return {"everyone": [*agents, "ghost"]}


class EntryGhost(Good):
    def entry(self, agents, params):
        return "ghost"


class Chance(Good):
    def channels(self, agents, params):
        pool = list(agents)
        random.shuffle(pool)
        return [Channel(a, b) for a, b in zip(pool, pool[1:], strict=False)]


class MutatesRoster(Good):
    def plan(self, agents, params=None):
        out = super().plan(agents, params)
        agents.reverse()
        return out


class SharedLists(Good):
    cache: dict = {}

    def plan(self, agents, params=None):
        key = tuple(agents)
        if key not in self.cache:
            self.cache[key] = super().plan(agents, params)
        return self.cache[key]


class HiddenReach(Good):
    """Plans a full mesh whatever its channels say."""

    def plan(self, agents, params=None):
        peers = {a: [b for b in agents if b != a] for a in agents}
        return Plan(peers=peers, groups={}, entry=agents[0])


class DropsOne(Good):
    def plan(self, agents, params=None):
        p = super().plan(agents, params)
        p.peers.pop(agents[-1], None)
        return p


class LaxValidate(Good):
    def validate(self, agents, params):
        return []


class SelfCrash(Good):
    def validate(self, agents, params):
        return super().validate(agents, params) if agents else []

    def channels(self, agents, params):
        return [Channel(agents[0], agents[1])] + super().channels(agents, params) if True else []


class NeedsTwo(Good):
    def channels(self, agents, params):
        return [Channel(agents[0], agents[1])]


class Disconnected(Good):
    def channels(self, agents, params):
        return [Channel(a, b) for a, b in zip(agents, agents[1:], strict=False) if a != agents[len(agents) // 2]]


class Cyclic(Good):
    def channels(self, agents, params):
        out = super().channels(agents, params)
        return out + ([Channel(agents[-1], agents[0])] if len(agents) > 2 else [])


class OneWay(Good):
    def channels(self, agents, params):
        return [Channel(a, b, directed=True) for a, b in zip(agents, agents[1:], strict=False)]


class Hubby(Good):
    def channels(self, agents, params):
        return [Channel(agents[0], b) for b in agents[1:]]


class NoKind(Good):
    kind = ""


class UnlistedParam(Good):
    allowed = frozenset()


class Remembers(Good):
    """Keeps the agents it has planned, so an agent that left stays in the next plan."""

    def __init__(self):
        self.seen = []

    def channels(self, agents, params):
        self.seen = [*self.seen, *[a for a in agents if a not in self.seen]]
        return [Channel(a, b) for a, b in zip(self.seen, self.seen[1:], strict=False)]


class CachesBySize(Good):
    """Plans a roster of the same size as the last one with the names of the last one."""

    last = None

    def plan(self, agents, params=None):
        if self.last is not None and len(self.last[0]) == len(agents):
            return self.last[1]
        out = super().plan(agents, params)
        self.last = (list(agents), out)
        return out


class Forks(Good):
    """A line that lets the first agent choose between the next two."""

    def channels(self, agents, params):
        return [Channel(agents[0], b, directed=True) for b in agents[1:3]] + [
            Channel(a, b, directed=True) for a, b in zip(agents[2:], agents[3:], strict=False)
        ]


class LinearButBothWays(Good):
    """Claims a line but each agent hands over both ways."""


class LoopsBack(Good):
    def channels(self, agents, params):
        n = len(agents)
        return [Channel(agents[i], agents[(i + 1) % n], directed=True) for i in range(n)] if n > 2 else []


class Joins(Good):
    """Two agents hand over to the same one."""

    def channels(self, agents, params):
        return [Channel(a, agents[-1], directed=True) for a in agents[:-1]]


def verdict(cls: type, inv_id: str, **kw) -> str:
    row = one_row(run_invariants(TopologySubject(cls, cls.__name__, **kw), [inv_id]))
    return row[2]


class WideOneWay(Good):
    """Claims a one-way channel but lets both sides answer."""

    def channels(self, agents, params):
        class Both(Channel):
            def reaches(self):
                return [(self.a, self.b), (self.b, self.a)]

        return [Both(a, b, directed=True) for a, b in zip(agents, agents[1:], strict=False)]


MUTANTS = [
    (ListClaims, "TO-11", {}),
    (UnknownClaim, "TO-11", {}),
    (TreeNotConnected, "TO-11", {}),
    (FalseClaim, "TO-10", {}),
    (Ghost, "TO-01", {}),
    (GroupGhost, "TO-01", {}),
    (EntryGhost, "TO-01", {}),
    (Chance, "TO-02", {}),
    (MutatesRoster, "TO-02", {}),
    (SharedLists, "TO-02", {}),
    (HiddenReach, "TO-03", {}),
    (DropsOne, "TO-03", {}),
    (Ghost, "TO-04", {}),
    (WideOneWay, "TO-04", {"params": lambda a: {"directed": True}}),
    (LaxValidate, "TO-05", {}),
    (NeedsTwo, "TO-06", {}),
    (Disconnected, "TO-07", {"guarantees": ("connected",)}),
    (Cyclic, "TO-07", {"guarantees": ("tree",)}),
    (OneWay, "TO-07", {"guarantees": ("symmetric",)}),
    (Hubby, "TO-07", {"guarantees": ("degree<=2",)}),
    (NoKind, "TO-08", {}),
    (UnlistedParam, "TO-08", {"params": lambda a: {"directed": False}}),
    (Remembers, "TO-09", {}),
    (CachesBySize, "TO-09", {}),
    (Forks, "TO-10", {"guarantees": ("linear",)}),
    (LinearButBothWays, "TO-10", {"guarantees": ("linear",)}),
    (LoopsBack, "TO-10", {"guarantees": ("linear",)}),
    (Joins, "TO-10", {"guarantees": ("linear",)}),
]


def test_good_is_correct() -> None:
    kw = {"guarantees": ("connected", "tree", "symmetric", "degree<=2")}
    assert {i: verdict(Good, i, **kw) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), "TO-10": "outside"}


def test_a_shape_that_guarantees_nothing_is_not_asked_about_guarantees() -> None:
    got = {i: verdict(Good, i) for i in INVARIANTS}
    assert got == {**dict.fromkeys(INVARIANTS, "ok"), "TO-07": OUTSIDE, "TO-10": OUTSIDE}


def test_a_shape_that_declares_no_guarantees_attribute_fails() -> None:
    class Bare:
        kind = "bare"
        allowed = frozenset()

        def plan(self, agents, params=None):
            return Plan()

        def validate(self, agents, params=None):
            return []

    assert verdict(Bare, "TO-11") == "fail"


def test_a_shape_that_declares_its_guarantees_is_checked_against_them() -> None:
    assert {i: verdict(Declares, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), "TO-10": "outside"}


def test_a_one_way_line_is_linear() -> None:
    kw = {"guarantees": ("connected", "tree", "linear"), "params": lambda a: {"directed": True}}
    assert {i: verdict(Good, i, **kw) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id", "kw"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i, _ in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str, kw: dict) -> None:
    assert verdict(cls, inv_id, **kw) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i, _ in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(TopologyConformance):
    plugin_class = Good
    guarantees = ("connected", "tree", "symmetric", "degree<=2")


# ---- the registered shapes -----------------------------------------------------------------------------------------


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "topology")


def test_every_registered_shape_is_covered() -> None:
    assert _registered() == sorted(REGISTERED)
