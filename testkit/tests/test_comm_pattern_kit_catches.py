#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The comm_pattern kit is mutation-tested: each broken pattern turns its named invariant red; registered ones pass."""

from __future__ import annotations

import random

import pytest
from mas.library.standard.lib.comm_pattern import CommPattern, Selection
from mas.runtime.registry import get_registry
from mas.testkit.contracts.comm_pattern import INVARIANTS, CommPatternConformance, CommPatternSubject, run_invariants


class Good(CommPattern):
    kind = "good"

    def choose(self, members, key, state, seed):
        return Selection((members[state.get("sent", 0) % len(members)],))


class Nobody(Good):
    def choose(self, members, key, state, seed):
        return Selection(())


class Stranger(Good):
    def choose(self, members, key, state, seed):
        return Selection(("zz",))


class Twice(Good):
    def choose(self, members, key, state, seed):
        return Selection((members[0], members[0]))


class Chance(Good):
    def choose(self, members, key, state, seed):
        return Selection((random.choice(members),))


class Counts(Good):
    n = 0

    def choose(self, members, key, state, seed):
        type(self).n = self.n + 1
        return Selection((members[self.n % len(members)],))


class Mutates(Good):
    def select(self, members, *, key="", state=None, seed=0):
        members.append("extra")
        return super().select(members[:-1], key=key, state=state, seed=seed)


class AnswersEmpty(Good):
    def select(self, members, *, key="", state=None, seed=0):
        return Selection(("a",))


class AcceptsAnything(Good):
    allowed = frozenset({"x"})

    def __post_init__(self):
        pass


class SkipsTheLast(Good):
    """Rotates, but over all members except the last: it is never reached."""

    def choose(self, members, key, state, seed):
        return Selection((members[state.get("sent", 0) % max(1, len(members) - 1)],))


class DeclaredFixedButMoves(Good):
    fairness = "fixed"


class DeclaredRotatingButStuck(Good):
    fairness = "rotating"

    def choose(self, members, key, state, seed):
        return Selection((members[0],))


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(CommPatternSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (Nobody, "CP-01"),
    (Stranger, "CP-01"),
    (Twice, "CP-01"),
    (Chance, "CP-02"),
    (Counts, "CP-03"),
    (Mutates, "CP-04"),
    (AnswersEmpty, "CP-05"),
    (AcceptsAnything, "CP-06"),
    (SkipsTheLast, "CP-07"),
    (DeclaredFixedButMoves, "CP-07"),
    (DeclaredRotatingButStuck, "CP-07"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(CommPatternConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "comm_pattern")


@pytest.mark.parametrize("name", _registered())
def test_registered_pattern_holds(name: str) -> None:
    cls = get_registry().resolve_by_type("comm_pattern", name).load_class()
    rows = run_invariants(CommPatternSubject(cls, name))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
