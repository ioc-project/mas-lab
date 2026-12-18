#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The authorizer kit is mutation-tested: each broken authorizer turns its named invariant red; real ones pass."""

from __future__ import annotations

import os
import random

import pytest
from mas.library.standard.lib.authorize import AuthorizeError, Authorizer, Decision
from mas.library.standard.plugins.authorize.providers import AllOf, AnyAuthenticated, AnyOf, Issued, Static, Team
from mas.testkit.contracts.authorizer import (
    INVARIANTS,
    AuthorizerConformance,
    AuthorizerSubject,
    run_invariants,
)

MEMBER = "kit-member"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["allow"],
    "properties": {"allow": {"type": "array", "items": {"type": "string"}}},
    "examples": [{"allow": ["kit-member"]}],
}


class Good(Authorizer):
    provider = "good"
    PARAMS_SCHEMA = SCHEMA

    def __init__(self, allow):
        self.allow = frozenset(allow)

    @classmethod
    def from_spec(cls, params, ctx):
        return cls(params["allow"])

    async def decide(self, subject, claims):
        return Decision(True, "allowed") if subject in self.allow else Decision(False, "not_listed")

    def subjects(self):
        return self.allow


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class WrongName(Good):
    provider = "other"


class WrongExample(Good):
    PARAMS_SCHEMA = {**SCHEMA, "examples": [{"allow": 5}]}


class CannotBuild(Good):
    @classmethod
    def from_spec(cls, params, ctx):
        raise KeyError("nothing")


class AcceptsAnything(Good):
    PARAMS_SCHEMA = {**SCHEMA, "additionalProperties": True}


class BoolAnswer(Good):
    async def decide(self, subject, claims):
        return subject in self.allow


class LoudCode(Good):
    async def decide(self, subject, claims):
        return Decision(subject in self.allow, "Not Listed")


class EchoesSubject(Good):
    async def decide(self, subject, claims):
        return Decision(subject in self.allow, f"no_{subject}".lower())


class AllowsUnknown(Good):
    async def decide(self, subject, claims):
        return Decision(True, "allowed")


class AllowsOnClaim(Good):
    async def decide(self, subject, claims):
        return Decision(subject in self.allow or "human" in claims, "allowed")


class AllowsEmptySubject(Good):
    async def decide(self, subject, claims):
        return Decision(subject in self.allow or not subject, "allowed")


class Sourced(Good):
    """Allows a listed subject that its source also names; any trouble with the source denies."""

    @classmethod
    def from_spec(cls, params, ctx):
        self = cls(params["allow"])
        self.source = ctx.service("any")
        return self

    async def decide(self, subject, claims):
        try:
            members = self.source("t")
            if not isinstance(members, list):
                raise TypeError("a list of members")
        except Exception:  # noqa: BLE001
            return Decision(False, "unavailable")
        return Decision(subject in self.allow and subject in members, "listed")


class FailsOpen(Sourced):
    async def decide(self, subject, claims):
        try:
            self.source("t")
        except Exception:  # noqa: BLE001
            return Decision(True, "allowed")
        return await super().decide(subject, claims)


class GarbageIsAllow(Sourced):
    async def decide(self, subject, claims):
        return Decision(bool(self.source("t")), "listed")


class SubjectsRaises(Sourced):
    def subjects(self):
        if self.source("t") != [MEMBER]:
            raise RuntimeError("the source is down")
        return self.allow


class Handed(Good):
    """Admits what the host issued: needs ``subjects`` to build."""

    NEEDS_ISSUED = True
    PARAMS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"subjects": {"type": "array", "items": {"type": "string"}}},
        "examples": [{"subjects": ["kit-member"]}],
    }

    @classmethod
    def from_spec(cls, params, ctx):
        if "subjects" not in params:
            raise AuthorizeError("no subjects")
        return cls(params["subjects"])


class BuildsBare(Handed):
    @classmethod
    def from_spec(cls, params, ctx):
        return cls(params.get("subjects", []))


class BuildsBareAndAllows(BuildsBare):
    async def decide(self, subject, claims):
        return Decision(True, "allowed")


class Mutates(Good):
    async def decide(self, subject, claims):
        claims["seen"] = True if isinstance(claims, dict) else None
        return await super().decide(subject, claims)


class Random(Good):
    async def decide(self, subject, claims):
        return Decision(random.random() < 0.5 and subject in self.allow, "allowed")


class CountsCalls(Good):
    calls = 0

    async def decide(self, subject, claims):
        type(self).calls += 1
        return Decision(subject in self.allow and type(self).calls % 2 == 0, "allowed")


class HidesRefs(Good):
    PARAMS_SCHEMA = {
        "type": "object",
        "additionalProperties": False,
        "required": ["policies"],
        "properties": {"policies": {"type": "array", "items": {"type": "string"}}},
        "examples": [{"policies": ["kit-allow"]}],
    }

    @classmethod
    def from_spec(cls, params, ctx):
        for name in params["policies"]:
            ctx.policy(name)
        return cls([])


class ReadsEnv(Good):
    async def decide(self, subject, claims):
        extra = os.environ.get("MUTANT_ALLOW")
        return Decision(subject in self.allow or extra == subject, "listed")


class WritesFile(Good):
    async def decide(self, subject, claims):
        with open("decided", "w") as handle:
            handle.write(subject)
        return await super().decide(subject, claims)


class NoParams(Good):
    PARAMS_SCHEMA = {k: v for k, v in SCHEMA.items() if k != "examples"}


def verdict(cls: type, inv_id: str) -> str:
    rows = run_invariants(AuthorizerSubject(lambda: cls, "good"), [inv_id])
    if not rows:
        return "outside"  # not in the provider's contract: it does not declare what the check needs
    (row,) = rows
    return row[2]


MUTANTS = [
    (BadSchema, "AZ-01"),
    (BuildsBare, "AZ-11"),
    (BuildsBareAndAllows, "AZ-11"),
    (WrongName, "AZ-01"),
    (WrongExample, "AZ-02"),
    (CannotBuild, "AZ-02"),
    (AcceptsAnything, "AZ-03"),
    (BoolAnswer, "AZ-04"),
    (LoudCode, "AZ-04"),
    (EchoesSubject, "AZ-04"),
    (AllowsUnknown, "AZ-05"),
    (AllowsOnClaim, "AZ-05"),
    (AllowsEmptySubject, "AZ-05"),
    (FailsOpen, "AZ-06"),
    (GarbageIsAllow, "AZ-06"),
    (SubjectsRaises, "AZ-06"),
    (Mutates, "AZ-07"),
    (Random, "AZ-08"),
    (CountsCalls, "AZ-08"),
    (HidesRefs, "AZ-09"),
    (ReadsEnv, "AZ-10"),
    (WritesFile, "AZ-10"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Sourced, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), "AZ-11": "outside"}


def test_a_provider_with_no_dependency_has_nothing_to_fail_closed_on() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == {**dict.fromkeys(INVARIANTS, "ok"), "AZ-11": "outside"}


def test_a_provider_that_needs_issued_subjects_passes() -> None:
    assert {i: verdict(Handed, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_provider_with_no_example_and_no_sample_fails() -> None:
    assert verdict(NoParams, "AZ-04") == "fail"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestStaticConformance(AuthorizerConformance):
    plugin_class = Static


class TestAnyAuthenticatedConformance(AuthorizerConformance):
    plugin_class = AnyAuthenticated


class TestTeamConformance(AuthorizerConformance):
    plugin_class = Team


class TestIssuedConformance(AuthorizerConformance):
    plugin_class = Issued


class TestAllConformance(AuthorizerConformance):
    plugin_class = AllOf


class TestAnyConformance(AuthorizerConformance):
    plugin_class = AnyOf


def test_the_kit_restores_the_process() -> None:
    env, cwd = os.environ, os.getcwd()
    run_invariants(AuthorizerSubject(lambda: Good, "good"))
    assert os.environ is env and os.getcwd() == cwd
