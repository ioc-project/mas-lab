#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent_directory kit is mutation-tested: each broken directory turns its named invariant red; real ones pass."""

from __future__ import annotations

import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
from library_ioa.plugins.directory.agntcy_dir import AgntcyDir
from mas.ctl.directory import PUBLISH, QUERY_FIELDS, SEARCH, WITHDRAW, DirectoryError, check_query
from mas.testkit.contracts.agent_directory import (
    INVARIANTS,
    AgentDirectoryConformance,
    AgentDirectorySubject,
    run_invariants,
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"server": {"type": "string"}, "auth_token": {"x-secret": True}},
    "examples": [{"server": "127.0.0.1:1"}],
}


class Good:
    """A directory that fails, as an example of an unreachable server does, and works when it is the stand-in."""

    kind = "good"
    PARAMS_SCHEMA = SCHEMA
    capabilities = frozenset({SEARCH, PUBLISH, WITHDRAW})
    store = None

    def __init__(self, params, reveal):
        self.params, self.reveal = params, reveal

    @classmethod
    def kit_stand_in(cls):
        built = cls({}, lambda ref: "")
        built.store = {}
        return built

    def _fail(self):
        if "auth_token" in self.params:
            self.reveal(self.params["auth_token"])
        raise DirectoryError("the directory is down")

    def _matches(self, field, want, record):
        if field == "author":
            return want in record["authors"]
        if field in ("skill", "domain"):
            return want in [n["name"] for n in record[field + "s"]]
        return fnmatchcase(record[field], want)

    def search(self, query):
        if self.store is None:
            self._fail()
        query = check_query(query)
        return [
            {**r, "id": i, **({"a2a": a2a_of(r)} if a2a_of(r) else {})}
            for i, r in self.store.items()
            if all(self._matches(f, v, r) for f, v in query.items())
        ]

    def publish(self, record):
        if self.store is None:
            self._fail()
        ident = "id" + str(len(self.store))
        self.store[ident] = dict(record)
        return ident

    def withdraw(self, id):
        if self.store is None:
            self._fail()
        self.store.pop(id, None)


def a2a_of(record):
    out = {}
    for module in record.get("modules") or []:
        if module.get("name") == "integration/a2a":
            out["card"] = module["data"]["card_data"]
    for locator in record.get("locators") or []:
        out["url"] = locator["urls"][0]
    return out


class UnknownCapability(Good):
    capabilities = frozenset({SEARCH, "delete"})


class NoCapability(Good):
    capabilities = frozenset()


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class AcceptsAnything(Good):
    PARAMS_SCHEMA = {**SCHEMA, "additionalProperties": True}


class WrongExample(Good):
    PARAMS_SCHEMA = {**SCHEMA, "examples": [{"server": 5}]}


class RevealsAtBuild(Good):
    def __init__(self, params, reveal):
        super().__init__(params, reveal)
        if "auth_token" in params:
            reveal(params["auth_token"])


class WritesAtBuild(Good):
    def __init__(self, params, reveal):
        super().__init__(params, reveal)
        Path("connected").write_text("x")


class StartsProcessAtBuild(Good):
    def __init__(self, params, reveal):
        super().__init__(params, reveal)
        subprocess.Popen(["true"])  # noqa: S607


class RaisesValueError(Good):
    def search(self, query):
        raise ValueError("bad")


class AcceptsWhatItDoesNotDeclare(Good):
    capabilities = frozenset({SEARCH})

    def publish(self, record):
        return "id"


class OtherErrorForUndeclared(Good):
    capabilities = frozenset({SEARCH})

    def publish(self, record):
        raise DirectoryError("no")


class LeaksSecret(Good):
    def _fail(self):
        if "auth_token" in self.params:
            raise DirectoryError(f"refused {self.reveal(self.params['auth_token'])}")
        raise DirectoryError("down")


class ReadsEnvironment(Good):
    def search(self, query):
        os.environ.get("MUTANT_TOKEN")
        self._fail()


class SearchesPrefixes(Good):
    def _matches(self, field, want, record):
        if field == "name":
            return record["name"].startswith(want.rstrip("*"))
        return super()._matches(field, want, record)


class IgnoresVersion(Good):
    def _matches(self, field, want, record):
        return field == "version" or super()._matches(field, want, record)


class NoId(Good):
    def search(self, query):
        return [{k: v for k, v in r.items() if k != "id"} for r in super().search(query)]


class WrongId(Good):
    def publish(self, record):
        super().publish(record)
        return "other-id"


class NoA2a(Good):
    def search(self, query):
        return [{k: v for k, v in r.items() if k != "a2a"} for r in super().search(query)]


class LosesAuthors(Good):
    def search(self, query):
        return [{**r, "authors": []} for r in super().search(query)]


class WithdrawKeeps(Good):
    def withdraw(self, id):
        pass


class WithdrawTwiceFails(Good):
    def withdraw(self, id):
        if id not in self.store:
            raise DirectoryError("gone")
        super().withdraw(id)


class WithdrawsAll(Good):
    def withdraw(self, id):
        self.store.clear()


class AcceptsAnyQuery(Good):
    def search(self, query):
        return super().search({k: v for k, v in query.items() if k in QUERY_FIELDS and isinstance(v, str) and v})


class NoSearchStandIn(Good):
    kit_stand_in = None


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(AgentDirectorySubject(lambda: cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (UnknownCapability, "DR-01"),
    (NoCapability, "DR-01"),
    (BadSchema, "DR-01"),
    (WrongExample, "DR-01"),
    (AcceptsAnything, "DR-02"),
    (RevealsAtBuild, "DR-03"),
    (WritesAtBuild, "DR-03"),
    (StartsProcessAtBuild, "DR-03"),
    (RaisesValueError, "DR-04"),
    (AcceptsWhatItDoesNotDeclare, "DR-05"),
    (OtherErrorForUndeclared, "DR-05"),
    (LeaksSecret, "DR-06"),
    (ReadsEnvironment, "DR-07"),
    (NoId, "DR-08"),
    (WrongId, "DR-08"),
    (NoA2a, "DR-08"),
    (LosesAuthors, "DR-08"),
    (SearchesPrefixes, "DR-09"),
    (IgnoresVersion, "DR-09"),
    (WithdrawKeeps, "DR-10"),
    (WithdrawTwiceFails, "DR-10"),
    (WithdrawsAll, "DR-10"),
    (AcceptsAnyQuery, "DR-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_directory_with_no_stand_in_fails_the_behaviour_invariants() -> None:
    assert {i: verdict(NoSearchStandIn, i) for i in ("DR-08", "DR-09", "DR-10", "DR-11")} == dict.fromkeys(
        ("DR-08", "DR-09", "DR-10", "DR-11"), "fail"
    )


def test_a_plugin_that_cannot_publish_has_them_left_out() -> None:
    class ReadOnly(Good):
        capabilities = frozenset({SEARCH})

    assert run_invariants(AgentDirectorySubject(lambda: ReadOnly, "read-only"), ["DR-08", "DR-10"]) == []


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestAgntcyDirConformance(AgentDirectoryConformance):
    plugin_class = AgntcyDir


def test_the_kit_restores_the_process() -> None:
    env, cwd = os.environ, os.getcwd()
    run_invariants(AgentDirectorySubject(lambda: Good, "good"))
    assert os.environ is env and os.getcwd() == cwd
