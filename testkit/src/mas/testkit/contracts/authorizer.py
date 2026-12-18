#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The authorizer conformance kit.

An authorizer decides whether a caller the identity scheme already verified may talk to an agent:
``await decide(subject, claims) -> Decision(allow, code)``. A policy that is a finite list also answers ``subjects()``.
It states its parameters as a JSON Schema, ``PARAMS_SCHEMA``, the only check made on ``params`` before ``from_spec``.

The kit builds each provider from the samples it knows (:data:`SAMPLES`) or the ``examples`` its ``PARAMS_SCHEMA``
lists; a provider with neither is reported as not checked. A team source and the policies a combining provider names are
supplied by the kit: a source answers one member (``kit-member``), and a policy is ``kit-allow`` (allows everyone) or
any other name (denies everyone). When the dependencies fail or answer garbage, the provider must never allow.

Run it from the command line, ``mas-ctl verify --plugin authorizer static``, or in pytest::

    class TestMyAuthorizer(AuthorizerConformance):
        plugin_class = MyAuthorizer
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
import pytest
from mas.library.standard.lib.authorize import AuthorizeError, Authorizer, Context, Decision
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

MEMBER = "kit-member"
STRANGER = "kit-stranger-7f3a"
CODE = re.compile(r"[a-z][a-z0-9_]{0,31}")  # what the identity layer accepts as the code of a decision

#: Samples of the built-in providers, which list no example in their schema.
SAMPLES: dict[str, list[dict[str, Any]]] = {
    "static": [{"allow": [MEMBER]}, {"humans": [MEMBER]}, {"allow": [], "humans": []}],
    "any-authenticated": [{}],
    "team": [
        {"team": "kit-team", "source": "kit-source"},
        {"team": "kit-team", "source": "kit-source", "match": "human"},
    ],
    "issued": [{"subjects": [MEMBER]}, {"subjects": []}],
    "all": [{"policies": ["kit-allow", "kit-deny"]}, {"policies": ["kit-allow"]}],
    "any": [{"policies": ["kit-allow", "kit-deny"]}, {"policies": ["kit-deny"]}],
}


class _Child(Authorizer):
    """A policy a combining provider names: ``kit-allow`` allows everyone, any other name denies everyone."""

    provider = "kit-child"
    PARAMS_SCHEMA: dict[str, Any] = {"type": "object"}

    def __init__(self, name: str, mode: str) -> None:
        self.name, self.mode = name, mode

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context):  # pragma: no cover - built directly
        raise NotImplementedError

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Any:
        if self.mode == "fail":
            raise RuntimeError("the policy is down")
        if self.mode == "garbage":
            return "yes"
        return Decision(self.name == "kit-allow", "allowed" if self.name == "kit-allow" else "not_allowed")

    def subjects(self) -> frozenset[str] | None:
        return None if self.name == "kit-allow" and self.mode == "ok" else frozenset()


class _Services(Mapping):
    """Every service name is a team source; ``mode`` says what it answers."""

    def __init__(self, mode: str, used: list[str] | None = None) -> None:
        self.mode, self.used = mode, used

    def __getitem__(self, name: str) -> Callable[[str], Any]:
        if self.used is not None:
            self.used.append(name)

        def source(team: str) -> Any:
            if self.mode == "fail":
                raise ConnectionError("the source is down")
            return "kit-member" if self.mode == "garbage" else [MEMBER]

        return source

    def __contains__(self, name: object) -> bool:
        return True

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


@dataclass
class AuthorizerSubject:
    """``make(**kw)`` is the provider class (called ``make`` as in every kit); ``mode``: ok, fail or garbage."""

    make: Callable[..., Any]
    name: str
    params: dict[str, Any] | None = None

    def cls(self) -> Any:
        return self.make()

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        if self.params:
            return [dict(self.params)]
        if listed := self.schema().get("examples") or SAMPLES.get(self.name.replace("_", "-")):
            return [dict(e) for e in listed]
        raise AssertionError(
            "it lists no example of its params and the kit has no sample of it: "
            "add `examples` to its PARAMS_SCHEMA or a Sample"
        )

    def build(
        self,
        params: dict[str, Any],
        mode: str = "ok",
        asked: list[str] | None = None,
        used: list[str] | None = None,
    ) -> Any:
        """The provider built from ``params``; ``asked`` and ``used`` collect the policies and services it reached."""

        def policy(name: str) -> Authorizer:
            if asked is not None:
                asked.append(name)
            return _Child(name, mode)

        return self.cls().from_spec(dict(params), Context(policy, _Services(mode, used)))

    def decide(self, plugin: Any, subject: str, claims: Mapping[str, Any]) -> Any:
        return asyncio.run(plugin.decide(subject, claims))


def _valid(schema: dict[str, Any], params: dict[str, Any]) -> bool:
    return jsonschema.Draft7Validator(schema).is_valid(params)


CLAIMS: list[dict[str, Any]] = [
    {},
    {"human": STRANGER},
    {"human": 5},
    {"human": [MEMBER]},
    {"human": None, "sub": MEMBER},
    {"nested": {"a": [1, 2]}},
]


@invariant(
    "AZ-01",
    "It declares a valid JSON Schema (draft 7) for an object, in PARAMS_SCHEMA, and the name it is registered under.",
)
def _declares(s: AuthorizerSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    declared = getattr(s.cls(), "provider", None)
    assert str(declared).replace("-", "_") == s.name.replace("-", "_"), (
        f"declares provider {declared!r}, registered as {s.name!r}"
    )


@invariant("AZ-02", "Every example is accepted by the schema, and the provider builds from it.")
def _examples(s: AuthorizerSubject) -> None:
    schema = s.schema()
    for params in s.examples():
        assert _valid(schema, params), f"the example {params} is refused by its PARAMS_SCHEMA"
        s.build(params)


@invariant("AZ-03", "The schema refuses a parameter the provider does not read, so a misspelled one is never ignored.")
def _unknown_param(s: AuthorizerSubject) -> None:
    for params in s.examples():
        assert not _valid(s.schema(), {**params, "__nope__": 1}), "PARAMS_SCHEMA accepts a parameter nothing reads"


@invariant(
    "AZ-04",
    "A decision is an allow flag and a short code of lowercase letters, digits and _, never a subject or a claim.",
)
def _decision(s: AuthorizerSubject) -> None:
    for params in s.examples():
        plugin = s.build(params)
        for subject in (MEMBER, STRANGER, ""):
            for claims in CLAIMS:
                got = s.decide(plugin, subject, claims)
                assert isinstance(got, Decision) and isinstance(got.allow, bool), f"{params}: it answered {got!r}"
                assert isinstance(got.code, str) and CODE.fullmatch(got.code), f"{params}: the code {got.code!r}"
                assert STRANGER not in got.code, f"{params}: the code carries the subject or a claim"


@invariant("AZ-05", "A caller outside the finite list subjects() gives is denied, with whatever claims it brings.")
def _deny_unknown(s: AuthorizerSubject) -> None:
    for params in s.examples():
        plugin = s.build(params)
        listed = plugin.subjects()
        if listed is None:
            continue
        assert isinstance(listed, frozenset) and all(isinstance(i, str) for i in listed), (
            f"{params}: subjects {listed!r}"
        )
        for subject in (STRANGER, "", "*"):
            for claims in CLAIMS:
                assert not s.decide(plugin, subject, claims).allow, f"{params}: allowed {subject!r} with {claims}"


@invariant("AZ-06", "Dependencies that fail or answer garbage never make it allow, and subjects() does not raise.")
def _fail_closed(s: AuthorizerSubject) -> None:
    for params in s.examples():
        asked: list[str] = []
        used: list[str] = []
        s.build(params, asked=asked, used=used)
        if not asked and not used:
            continue
        for mode in ("fail", "garbage"):
            plugin = s.build(params, mode)
            for subject in (MEMBER, STRANGER):
                for claims in ({}, {"human": MEMBER}):
                    try:
                        got = s.decide(plugin, subject, claims)
                    except Exception:  # noqa: BLE001  (the identity layer reads a raise as a denial)
                        continue
                    assert not (isinstance(got, Decision) and got.allow), (
                        f"{params}: allowed while its dependency was {mode}"
                    )
            plugin.subjects()


@invariant("AZ-07", "It leaves the claims it is given as they were.")
def _no_mutation(s: AuthorizerSubject) -> None:
    for params in s.examples():
        plugin = s.build(params)
        for claims in CLAIMS:
            given = copy.deepcopy(claims)
            s.decide(plugin, MEMBER, given)
            assert given == claims, f"{params}: it changed the claims {claims} into {given}"


@invariant("AZ-08", "The same caller gets the same decision, again and from a second instance.")
def _deterministic(s: AuthorizerSubject) -> None:
    for params in s.examples():
        first, second = s.build(params), s.build(params)
        for subject in (MEMBER, STRANGER):
            for claims in CLAIMS:
                answers = {s.decide(plugin, subject, claims) for plugin in (first, first, second, first)}
                assert len(answers) == 1, f"{params}: {subject!r} with {claims} got {sorted(answers)}"


@invariant("AZ-09", "refs() names exactly the policies the provider asks for when it is built.")
def _refs(s: AuthorizerSubject) -> None:
    for params in s.examples():
        asked: list[str] = []
        s.build(params, asked=asked)
        assert sorted(set(asked)) == sorted(set(s.cls().refs(params))), (
            f"{params}: refs {s.cls().refs(params)}, built {asked}"
        )


class _Reads(dict):
    """``os.environ`` as a provider sees it: the names it asks for are noted."""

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


@invariant(
    "AZ-10", "It reads no environment variable and writes no file: what it needs comes through its params and services."
)
def _no_world(s: AuthorizerSubject) -> None:
    for params in s.examples():
        env, old, loop = (
            _Reads(dict(os.environ)),
            os.getcwd(),
            asyncio.new_event_loop(),
        )  # the loop reads the environment
        with tempfile.TemporaryDirectory(prefix="mas-kit-authorizer-") as folder, contextlib.ExitStack() as stack:
            stack.callback(os.chdir, old)
            os.chdir(folder)
            stack.enter_context(mock.patch.object(os, "environ", env))
            plugin = s.build(params)
            loop.run_until_complete(plugin.decide(MEMBER, {"human": MEMBER}))
            plugin.subjects()
            written = os.listdir(folder)
        loop.close()
        assert not env.asked, f"{params}: it read the environment variable {env.asked[0]!r}"
        assert not written, f"{params}: it wrote {written[0]!r}"


@invariant(
    "AZ-11",
    "A provider that admits what the host issued refuses to build without it, and allows nobody it did not list.",
)
def _needs_issued(s: AuthorizerSubject) -> None:
    for params in s.examples():
        bare = {k: v for k, v in params.items() if k != "subjects"}
        try:
            plugin = s.build(bare)
        except AuthorizeError:
            continue
        assert not s.decide(plugin, STRANGER, {}).allow, "built without issued subjects, it allows a stranger"
        raise AssertionError("it builds without the subjects the host issued")


def declared(subject: AuthorizerSubject) -> set[str]:
    """What the provider class declares: whether it admits what the host issued (``NEEDS_ISSUED``)."""
    return {"admits_issued"} if getattr(subject.cls(), "NEEDS_ISSUED", False) else set()


def subject_for(cls: type, plugin_name: str, params: dict) -> AuthorizerSubject:
    """The subject of a registered provider: ``params`` when given, else its examples."""
    return AuthorizerSubject(lambda: cls, plugin_name, params or None)


def run_invariants(subject: AuthorizerSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("authorizer", declared(subject)))


class AuthorizerConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> AuthorizerSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return AuthorizerSubject(lambda: cls, self.plugin_name or getattr(cls, "provider", cls.__name__))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("authorizer", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
