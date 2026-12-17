#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The team source conformance kit.

A team source says who is in a team: ``members(team) -> list of ids``. The ``team`` authorization provider reads it at
every decision. It reads no environment variable and writes no file, gives the same answer twice, answers a list of
non-empty strings, and says nothing of a team that does not exist.

Run it from the command line, ``mas-ctl verify --plugin team_source inline``, or in pytest::

    class TestMySource(TeamSourceConformance):
        plugin_class = MySource
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

GHOST = "kit-no-such-team-7f3a"


@dataclass
class TeamSourceSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        if self.params is not None:
            return [self.params]
        schema = self.schema()
        if examples := schema.get("examples"):
            return [dict(e) for e in examples]
        if not jsonschema.Draft7Validator(schema).is_valid({}):
            raise NotChecked("its PARAMS_SCHEMA requires parameters and lists no example of them")
        return [{}]

    def build(self, params: dict[str, Any]) -> Any:
        return self.cls().from_spec(dict(params))


def _valid(schema: dict[str, Any], params: dict[str, Any]) -> bool:
    return jsonschema.Draft7Validator(schema).is_valid(params)


@invariant("TS-01", "It declares a valid JSON Schema (draft 7) for an object in PARAMS_SCHEMA; its examples fit it.")
def _declares(s: TeamSourceSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert _valid(schema, params), f"its own example {params} is refused by its PARAMS_SCHEMA"


@invariant("TS-02", "The schema refuses a parameter the source does not read, so a misspelled one is never ignored.")
def _unknown_param(s: TeamSourceSubject) -> None:
    schema = s.schema()
    for params in s.examples():
        assert not _valid(schema, {**params, "__nope__": 1}), "PARAMS_SCHEMA accepts a parameter nothing reads"


@invariant("TS-03", "members() answers a list of non-empty strings, for a team it has and for one it has not.")
def _list(s: TeamSourceSubject) -> None:
    for params in s.examples():
        source = s.build(params)
        for team in ("kit-team", GHOST):
            found = source.members(team)
            assert isinstance(found, list), f"members({team!r}) answered {type(found).__name__}, not a list"
            assert all(isinstance(m, str) and m for m in found), f"members({team!r}) holds a non-string or an empty id"


@invariant("TS-04", "A team that does not exist has no members.")
def _ghost(s: TeamSourceSubject) -> None:
    for params in s.examples():
        assert s.build(params).members(GHOST) == [], "an unknown team is not empty"


@invariant("TS-05", "The same question gets the same answer, from the same source and from a second one.")
def _same(s: TeamSourceSubject) -> None:
    for params in s.examples():
        first, second = s.build(params), s.build(params)
        for team in ("kit-team", GHOST):
            assert sorted(first.members(team)) == sorted(first.members(team)) == sorted(second.members(team)), (
                f"members({team!r}) changed between two calls"
            )


@invariant("TS-06", "It leaves the list it returned its own: changing it does not change the next answer.")
def _own_list(s: TeamSourceSubject) -> None:
    for params in s.examples():
        source = s.build(params)
        before = list(source.members("kit-team"))
        source.members("kit-team").append("kit-intruder")
        assert source.members("kit-team") == before, "a caller changed the team by editing the list it was given"


class _Reads(dict):
    def __init__(self, data: dict[str, str]) -> None:
        super().__init__(data)
        self.asked: list[str] = []

    def __getitem__(self, key: str) -> str:
        self.asked.append(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.asked.append(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.asked.append(str(key))
        return super().__contains__(key)


@invariant("TS-07", "It reads no environment variable and writes no file: what it needs comes through its params.")
def _no_world(s: TeamSourceSubject) -> None:
    for params in s.examples():
        env, old = _Reads(dict(os.environ)), os.getcwd()
        with tempfile.TemporaryDirectory(prefix="mas-kit-team-source-") as folder:
            os.chdir(folder)
            try:
                with mock.patch.object(os, "environ", env):
                    s.build(params).members("kit-team")
                written = os.listdir(folder)
            finally:
                os.chdir(old)
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"
        assert not written, f"{params}: it wrote {written[0]!r}"


def subject_for(cls: type, plugin_name: str, params: dict) -> TeamSourceSubject:
    return TeamSourceSubject(lambda: cls, plugin_name, params or None)


def run_invariants(subject: TeamSourceSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class TeamSourceConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> TeamSourceSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return TeamSourceSubject(lambda: cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
