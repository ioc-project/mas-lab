#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The communication pattern conformance kit.

A communication pattern says which members of a group one send goes to. It is a pure function of the members, the
send key, the state the caller keeps (``sent``) and the seed. This kit asks it over groups of one to five members.

Run it from the command line, ``mas-ctl verify --plugin comm_pattern round_robin``, or in pytest::

    class TestMyPattern(CommPatternConformance):
        plugin_class = MyPattern
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

GROUPS = (["a"], ["a", "b"], ["a", "b", "c"], ["w", "x", "y", "z", "v"])


@dataclass
class CommPatternSubject:
    make: Callable[[], Any]
    name: str


def _grid():
    return [(g, sent, seed) for g in GROUPS for sent in (0, 1, 2, 7, 100) for seed in (0, 3)]


def _pick(p: Any, group: list[str], sent: int, seed: int):
    return p.select(list(group), key="k", state={"sent": sent}, seed=seed)


@invariant("CP-01", "It picks a non-empty subset of the group, in the group's order, for any group, count and seed.")
def _subset(s: CommPatternSubject) -> None:
    p = s.make()
    for group, sent, seed in _grid():
        got = list(_pick(p, group, sent, seed).members)
        assert got, f"group {group}, sent {sent}: nobody is selected"
        assert set(got) <= set(group), f"group {group}: it selected {got}, which is not in the group"
        assert len(set(got)) == len(got), f"group {group}: it selected a member twice: {got}"
        assert got == [m for m in group if m in got], f"group {group}: {got} is not in the group's order"


@invariant("CP-02", "The same arguments give the same selection: it is a function, not a source of chance.")
def _deterministic(s: CommPatternSubject) -> None:
    p = s.make()
    for group, sent, seed in _grid():
        assert _pick(p, group, sent, seed) == _pick(p, group, sent, seed), f"group {group}, sent {sent}: it varies"


@invariant(
    "CP-03", "It is a Mealy machine with no hidden state: after other sends, a send gets what a fresh pattern gives."
)
def _no_hidden_state(s: CommPatternSubject) -> None:
    used = s.make()
    for group, sent, seed in _grid():
        assert _pick(used, group, sent, seed) == _pick(s.make(), group, sent, seed), (
            f"group {group}, sent {sent}: a pattern that has made other selections answers differently"
        )


@invariant("CP-04", "It leaves the group and the state it is given as they were.")
def _no_mutation(s: CommPatternSubject) -> None:
    p = s.make()
    group, state = ["a", "b", "c"], {"sent": 4}
    p.select(group, key="k", state=state, seed=1)
    assert group == ["a", "b", "c"] and state == {"sent": 4}, "it changed the group or the state it was given"


@invariant("CP-05", "A group with no member is refused with the pattern error, not answered.")
def _empty(s: CommPatternSubject) -> None:
    p = s.make()
    try:
        got = p.select([], key="k", state={}, seed=0)
    except Exception as exc:
        assert type(exc).__name__ == "CommPatternError", f"an empty group raised {type(exc).__name__}"
        return
    raise AssertionError(f"an empty group was answered with {got}")


@invariant("CP-06", "It refuses a parameter it does not read.")
def _params(s: CommPatternSubject) -> None:
    p = s.make()
    if not hasattr(type(p), "allowed"):
        raise NotChecked("the plugin does not declare which parameters it reads")
    try:
        type(p)(params={"__nope__": 1})
    except Exception as exc:
        assert type(exc).__name__ == "CommPatternError", f"an unknown parameter raised {type(exc).__name__}"
        return
    raise AssertionError("an unknown parameter was accepted")


ROUNDS = 3


def _sequence(p: Any, group: list[str], seed: int) -> list[tuple[str, ...]]:
    return [tuple(_pick(p, group, sent, seed).members) for sent in range(ROUNDS * len(group))]


@invariant(
    "CP-07",
    "A pattern that rotates reaches every member over enough sends; one that is fixed gives the same selection "
    "at every send. It says which with a class attribute ``fairness`` (``rotating`` or ``fixed``), else the kit "
    "tells from what it does.",
)
def _fair(s: CommPatternSubject) -> None:
    p = s.make()
    declared = getattr(type(p), "fairness", None)
    if declared not in (None, "rotating", "fixed"):
        raise AssertionError(f"fairness is {declared!r}, not 'rotating' or 'fixed'")
    for group in (g for g in GROUPS if len(g) > 1):
        for seed in (0, 3):
            seq = _sequence(p, group, seed)
            varies = len(set(seq)) > 1
            kind = declared or ("rotating" if varies else "fixed")
            if kind == "fixed":
                assert not varies, f"group {group}: a fixed pattern changed its selection between sends: {seq[:4]}"
                continue
            reached = {m for chosen in seq for m in chosen}
            assert reached == set(group), (
                f"group {group}: a rotating pattern never reached {sorted(set(group) - reached)} in {len(seq)} sends"
            )


def run_invariants(subject: CommPatternSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class CommPatternConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> CommPatternSubject:
        return CommPatternSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
