#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent directory conformance kit.

An agent directory (``type: agent_directory``) is a plugin that lists and finds agent records: ``search``,
``publish`` and ``withdraw``. It is built with ``(params, reveal)`` and does nothing at construction. It declares
what it can do in ``capabilities`` and refuses the rest with ``Unsupported``. Its failures are ``DirectoryError`` and
nothing else, and no error text holds a secret. It reads no process environment.

The kit builds it with the ``examples`` its ``PARAMS_SCHEMA`` lists. A plugin that needs a server lists an example whose
address answers nothing, so every call fails and the kit checks the manner of failing, not a real directory.

What a directory does when it works (DR-08 to DR-11) is checked on a working instance. The plugin gives one with a
class method ``kit_stand_in()``: an instance over a directory in memory that contacts nothing. A plugin without it has
those invariants reported as skipped.

Run it from the command line, ``mas-ctl verify --plugin agent_directory agntcy-dir``, or in pytest::

    class TestMyDirectory(AgentDirectoryConformance):
        plugin_class = MyDirectory
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

CANARY = "kit-secret-3c9a41d2e7"
OPS = ("search", "publish", "withdraw")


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


@dataclass
class AgentDirectorySubject:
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
            raise AssertionError(
                "its PARAMS_SCHEMA requires parameters and lists no example of them: add `examples` to it"
            )
        return [{}]

    def secrets(self) -> dict[str, Any]:
        """A reference for each parameter the schema marks ``x-secret``."""
        from mas.runtime.secrets import SecretRef

        props = self.schema().get("properties") or {}
        return {k: SecretRef(name="kit-secret") for k, v in props.items() if isinstance(v, dict) and v.get("x-secret")}

    def build(self, params: dict[str, Any], revealed: list[str] | None = None, secret: bool = False) -> Any:
        def reveal(_ref: Any) -> str:
            if revealed is not None:
                revealed.append(CANARY)
            return CANARY

        return self.cls()(({**params, **self.secrets()} if secret else dict(params)), reveal)

    def working(self) -> Any:
        """A working directory over a store in memory, from the plugin's ``kit_stand_in``."""
        make = getattr(self.cls(), "kit_stand_in", None)
        if make is None:
            raise AssertionError("the plugin has no kit_stand_in(): there is no working directory to run this on")
        return make()

    def call(self, directory: Any, op: str) -> Any:
        if op == "search":
            return directory.search({"name": "kit-agent", "version": "1", "author": "kit"})
        if op == "publish":
            return directory.publish({"name": "kit-agent", "version": "1"})
        return directory.withdraw("kit0record0id00")


def _error() -> type:
    from mas.ctl.directory import DirectoryError

    return DirectoryError


@invariant(
    "DR-01",
    "It declares its kind, a non-empty subset of search, publish and withdraw as capabilities, and its parameters as a "
    "valid JSON Schema (draft 7) for an object; its examples fit.",
)
def _declares(s: AgentDirectorySubject) -> None:
    from mas.ctl.directory import CAPABILITIES

    directory = s.build(s.examples()[0])
    assert isinstance(getattr(directory, "kind", None), str) and directory.kind, "it declares no kind"
    caps = getattr(directory, "capabilities", None)
    assert caps, "it declares no capability"
    assert set(caps) <= CAPABILITIES, f"it declares the unknown capability {sorted(set(caps) - CAPABILITIES)[0]!r}"
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"


@invariant("DR-02", "The schema refuses a parameter the plugin does not read, so a misspelled one is never ignored.")
def _unknown_param(s: AgentDirectorySubject) -> None:
    schema = s.schema()
    for params in s.examples():
        assert not jsonschema.Draft7Validator(schema).is_valid({**params, "__nope__": 1}), (
            "PARAMS_SCHEMA accepts a parameter nothing reads"
        )


@invariant("DR-03", "Building it contacts nothing: no secret revealed, no child process, no file.")
def _quiet_build(s: AgentDirectorySubject) -> None:
    for params in s.examples():
        revealed: list[str] = []
        old = os.getcwd()
        with tempfile.TemporaryDirectory(prefix="mas-kit-directory-") as folder:
            os.chdir(folder)
            try:
                with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started a process")):
                    s.build(params, revealed, secret=True)
                written = os.listdir(folder)
            finally:
                os.chdir(old)
        assert not revealed, f"{params}: building it revealed a secret"
        assert not written, f"{params}: building it wrote {written[0]!r}"


@invariant("DR-04", "An operation it declares returns or fails with DirectoryError, and with nothing else.")
def _only_directory_errors(s: AgentDirectorySubject) -> None:
    for params in s.examples():
        directory = s.build(params)
        for op in sorted(set(directory.capabilities) & set(OPS)):
            try:
                s.call(directory, op)
            except _error():
                pass
            except Exception as exc:
                raise AssertionError(f"{params}: {op} raised {type(exc).__name__}, not DirectoryError") from exc


@invariant("DR-05", "An operation it does not declare raises Unsupported.")
def _undeclared(s: AgentDirectorySubject) -> None:
    from mas.ctl.directory import Unsupported

    for params in s.examples():
        directory = s.build(params)
        for op in sorted(set(OPS) - set(directory.capabilities)):
            try:
                s.call(directory, op)
            except Unsupported:
                continue
            except Exception as exc:
                raise AssertionError(f"{params}: {op} (not declared) raised {type(exc).__name__}") from exc
            raise AssertionError(f"{params}: {op} is not in its capabilities and was not refused")


@invariant("DR-06", "A revealed secret never reaches an error text, the output or the standard error.")
def _no_leak(s: AgentDirectorySubject) -> None:
    import contextlib
    import io

    for params in s.examples():
        out, seen = io.StringIO(), []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            directory = s.build(params, secret=True)
            for op in sorted(set(directory.capabilities) & set(OPS)):
                try:
                    s.call(directory, op)
                except Exception as exc:  # the kit checks the text for the same reason the runner keeps the type only
                    seen.append(str(exc))
        seen.append(out.getvalue())
        assert not any(CANARY in text for text in seen), f"{params}: a revealed secret reached an error or the output"


@invariant("DR-07", "It reads no process environment.")
def _no_environment(s: AgentDirectorySubject) -> None:
    for params in s.examples():
        env = _Reads(dict(os.environ))
        with mock.patch.object(os, "environ", env):
            directory = s.build(params, secret=True)
            for op in sorted(set(directory.capabilities) & set(OPS)):
                try:
                    s.call(directory, op)
                except _error():
                    pass
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"


def _record(name: str, version: str = "1", author: str = "kit", **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "version": version,
        "schema_version": "1.1.0",
        "authors": [author],
        "skills": [{"name": "natural_language_processing/text_completion", "id": 10201}],
        "domains": [{"name": "technology/software"}],
        **more,
    }


def _working(s: AgentDirectorySubject) -> Any:
    """A working directory able to search, publish and withdraw: asked only of a directory that declares all three
    (the ``full_ops`` feature), and it must then bring a stand-in to run them on."""
    return s.working()


@invariant(
    "DR-08",
    "Searching an empty directory finds nothing. A record that was published is found by its name, with its id (the "
    "one publish returned), name, version, authors, skills and domains; its A2A url and card are given when it has "
    "them.",
)
def _publish_then_search(s: AgentDirectorySubject) -> None:
    directory = _working(s)
    assert directory.search({"name": "kit-a"}) == [], "an empty directory found a record"
    card = {"name": "kit-a", "url": "http://127.0.0.1:9"}
    record = _record(
        "kit-a",
        locators=[{"type": "url", "urls": ["http://127.0.0.1:9"]}],
        modules=[{"name": "integration/a2a", "data": {"card_data": card, "card_schema_version": "v0.3.0"}}],
    )
    ident = directory.publish(record)
    assert isinstance(ident, str) and ident, "publish returned no id"
    (found,) = directory.search({"name": "kit-a"})
    assert found.get("id") == ident, "the record found has not the id publish returned"
    for key in ("name", "version", "authors", "skills", "domains"):
        assert found.get(key) == record[key], f"the record found has a different {key}"
    assert (found.get("a2a") or {}).get("url") == "http://127.0.0.1:9", "the A2A url of the record is not given"
    assert (found.get("a2a") or {}).get("card") == card, "the A2A card of the record is not given"


@invariant(
    "DR-09",
    "A query matches exactly one, none or many records: each field narrows it (name, version, author, skill, domain), "
    "all of them must match, and a value without a wildcard is not a prefix or a part.",
)
def _exact_none_many(s: AgentDirectorySubject) -> None:
    directory = _working(s)
    ids = {
        directory.publish(_record("kit-a", "1")),
        directory.publish(_record("kit-a", "2")),
        directory.publish(_record("kit-b", "1", author="other")),
    }
    assert len(ids) == 3, "three different records got fewer than three ids"

    def count(**query: str) -> int:
        return len(directory.search(query))

    assert count(name="kit-a") == 2, "two records have the name and it did not find both"
    assert count(name="kit-a", version="2") == 1, "name and version did not narrow to one"
    assert count(name="kit-a", version="3") == 0, "an unknown version found a record"
    assert count(name="kit-a", author="other") == 0, "name and author did not both have to match"
    assert count(author="other") == 1 and count(author="kit") == 2, "the author did not select"
    assert count(skill="natural_language_processing/text_completion") == 3, "the skill did not select"
    assert count(domain="technology/software") == 3, "the domain did not select"
    assert count(domain="technology") == 0, "a part of a domain name matched without a wildcard"
    assert count(name="kit") == 0, "a prefix of a name matched without a wildcard"
    assert count(name="kit-*") == 3, "a glob did not match"


@invariant("DR-10", "After withdraw the record is no longer found; withdrawing it again is not an error.")
def _withdraw(s: AgentDirectorySubject) -> None:
    directory = _working(s)
    keep = directory.publish(_record("kit-keep"))
    gone = directory.publish(_record("kit-gone"))
    directory.withdraw(gone)
    assert directory.search({"name": "kit-gone"}) == [], "a withdrawn record is still found"
    assert [r["id"] for r in directory.search({"name": "kit-keep"})] == [keep], "withdraw removed another record"
    directory.withdraw(gone)


@invariant(
    "DR-11",
    "A query with an unknown field, an empty value or a value that is not a string is refused with DirectoryError.",
)
def _bad_query(s: AgentDirectorySubject) -> None:
    directory = _working(s)
    for query in ({"colour": "red"}, {"name": ""}, {"name": 5}, {"name": None}, "name"):
        try:
            directory.search(query)
        except _error():
            continue
        raise AssertionError(f"the query {query!r} was not refused")


def subject_for(cls: type, plugin_name: str, params: dict) -> AgentDirectorySubject:
    return AgentDirectorySubject(lambda: cls, plugin_name, params or None)


def declared(subject: AgentDirectorySubject) -> set[str]:
    """``full_ops`` when its class declares search, publish and withdraw in ``capabilities``."""
    if {"search", "publish", "withdraw"} <= set(subject.cls().capabilities):
        return {"full_ops"}
    return set()


def run_invariants(subject: AgentDirectorySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("agent_directory", declared(subject)))


class AgentDirectoryConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> AgentDirectorySubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return AgentDirectorySubject(lambda: cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        rows = run_invariants(self._subject(), [inv_id])
        if not rows:
            pytest.skip("not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}"
