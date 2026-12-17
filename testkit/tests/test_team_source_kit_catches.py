#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The team_source kit is mutation-tested: each broken source turns its named invariant red; real ones pass."""

from __future__ import annotations

import os

import pytest
from mas.library.standard.lib.authorize import TeamSource
from mas.library.standard.plugins.authorize.sources import InlineTeams
from mas.testkit.contracts.team_source import (
    INVARIANTS,
    TeamSourceConformance,
    TeamSourceSubject,
    run_invariants,
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["teams"],
    "properties": {"teams": {"type": "object"}},
    "examples": [{"teams": {"kit-team": ["kit-member"]}}],
}


class Good(TeamSource):
    PARAMS_SCHEMA = SCHEMA

    def __init__(self, teams):
        self.teams = teams

    @classmethod
    def from_spec(cls, params):
        return cls(params["teams"])

    def members(self, team):
        return list(self.teams.get(team, []))


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class WrongExample(Good):
    PARAMS_SCHEMA = {**SCHEMA, "examples": [{"teams": 5}]}


class AcceptsAnything(Good):
    PARAMS_SCHEMA = {**SCHEMA, "additionalProperties": True}


class ReturnsTuple(Good):
    def members(self, team):
        return tuple(self.teams.get(team, []))


class ReturnsEmptyId(Good):
    def members(self, team):
        return [*self.teams.get(team, []), ""]


class InventsAGhostTeam(Good):
    def members(self, team):
        return self.teams.get(team, ["someone"])


class Drifts(Good):
    calls = 0

    def members(self, team):
        type(self).calls += 1
        return [*self.teams.get(team, []), f"m{self.calls}"] if team == "kit-team" else []


class ShowsItsList(Good):
    def members(self, team):
        return self.teams.setdefault(team, [])


class ReadsEnv(Good):
    def members(self, team):
        os.environ.get("HOME")
        return super().members(team)


class WritesFile(Good):
    def members(self, team):
        open("cache.txt", "w").close()
        return super().members(team)


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(TeamSourceSubject(lambda: cls, "good"), [inv_id])
    return row[2]


MUTANTS = [
    (BadSchema, "TS-01"),
    (WrongExample, "TS-01"),
    (AcceptsAnything, "TS-02"),
    (ReturnsTuple, "TS-03"),
    (ReturnsEmptyId, "TS-03"),
    (InventsAGhostTeam, "TS-04"),
    (Drifts, "TS-05"),
    (ShowsItsList, "TS-06"),
    (ReadsEnv, "TS-07"),
    (WritesFile, "TS-07"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestInlineConformance(TeamSourceConformance):
    plugin_class = InlineTeams
