#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The built-in authorizers: ``static``, ``any-authenticated``, ``team``, and the combinations ``all`` and ``any``."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from typing import Any, ClassVar, Self

from mas.library.standard.lib.authorize import (
    ALLOWED,
    AuthorizeError,
    Authorizer,
    Context,
    Decision,
    SharedSubjects,
    lookup_team_source,
)
from mas.library.standard.lib.identity.rules import validate

NOT_LISTED = "not_listed"
NO_HUMAN = "no_human"
UNAVAILABLE = "unavailable"
NOT_ALLOWED = "not_allowed"

_NAMES = {"type": "array", "items": {"type": "string", "minLength": 1}}


def _human(claims: Mapping[str, Any]) -> str:
    """The verified ``human`` claim, when it is a string."""
    value = claims.get("human")
    return value if isinstance(value, str) else ""


class Static(Authorizer):
    """A list. ``allow`` names subjects; ``humans`` names the humans a verified ``human`` claim must be.

    A caller passes when its subject is in ``allow`` or its ``human`` claim is in ``humans``. The two keys are
    separate on purpose: say ``all`` of two policies to ask for both. ``allow: []`` allows nobody.
    """

    provider: ClassVar[str] = "static"
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"allow": _NAMES, "humans": _NAMES},
    }

    def __init__(self, allow: Iterable[str] | None, humans: Iterable[str] | None) -> None:
        self._allow = allow.members() if isinstance(allow, SharedSubjects) else frozenset(allow or ())
        self._humans = frozenset(humans or ())
        self._lists_humans = humans is not None

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        if "allow" not in params and "humans" not in params:
            raise AuthorizeError("static needs allow, humans or both (allow: [] allows nobody)")
        return cls(params.get("allow"), params.get("humans"))

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        human = _human(claims)
        if subject in self._allow or (human and human in self._humans):
            return Decision(True, ALLOWED)
        return Decision(False, NOT_LISTED if human or not self._lists_humans else NO_HUMAN)

    def subjects(self) -> frozenset[str] | None:
        return None if self._lists_humans else self._allow


class AnyAuthenticated(Authorizer):
    """Every caller the identity scheme verified. Writing it is the explicit way to say "anyone with a valid key"."""

    provider: ClassVar[str] = "any-authenticated"
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {"type": "object", "additionalProperties": False, "properties": {}}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        return cls()

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        return Decision(True, ALLOWED)


class Team(Authorizer):
    """The members of a team kept somewhere else (a directory, a chat tool, a spreadsheet).

    ``source`` names a handle the host provides, or an installed ``team_source`` plugin (built from ``source_params``):
    a plain function ``team name -> the member ids``. It is read at every
    decision, so a change of the team shows at once. ``match`` says what the member ids are: ``subject`` (the default)
    or the verified ``human`` claim. A source that fails or answers anything but a list of strings denies
    (``unavailable``); it is never read as an empty team that allows by accident.
    """

    provider: ClassVar[str] = "team"
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "required": ["team", "source"],
        "additionalProperties": False,
        "properties": {
            "team": {"type": "string", "minLength": 1},
            "source": {"type": "string", "minLength": 1},
            "source_params": {"type": "object"},
            "match": {"enum": ["subject", "human"]},
        },
    }

    def __init__(self, team: str, source: Callable[[str], Iterable[str]], match: str) -> None:
        self._team = team
        self._source = source
        self._match = match

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        name = params["source"]
        plugin = lookup_team_source(name) if name not in ctx.services else None
        if plugin is None:
            source = ctx.service(name)
        else:
            if problems := validate(dict(params.get("source_params") or {}), plugin.PARAMS_SCHEMA):
                raise AuthorizeError(f"team source {name!r}: params {problems[0]}")
            source = plugin.from_spec(dict(params.get("source_params") or {})).members
        return cls(params["team"], source, params.get("match", "subject"))

    def _members(self) -> frozenset[str]:
        members = self._source(self._team)
        if isinstance(members, (str, bytes)) or not all(isinstance(m, str) for m in members):
            raise TypeError("a team source answers a list of strings")
        return frozenset(members)

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        who = subject if self._match == "subject" else _human(claims)
        try:
            members = await asyncio.to_thread(self._members)
        except Exception:  # whatever the source says may hold a value: only that it failed is kept
            return Decision(False, UNAVAILABLE)
        if who and who in members:
            return Decision(True, ALLOWED)
        return Decision(False, NOT_LISTED if who or self._match == "subject" else NO_HUMAN)

    def subjects(self) -> frozenset[str] | None:
        if self._match != "subject":
            return None
        try:
            return self._members()
        except Exception:  # the connection check fails closed while the source is down
            return frozenset()


class Issued(Authorizer):
    """Exactly the identities the host issued for this MAS: no list in the manifest, no group to name.

    ``mas-ctl`` asks each identity scheme of the bound agents that can ``issue`` for the subject it will show, and puts
    them in ``subjects`` when it binds. A caller passes when its subject is one of them. With none issued, nobody
    passes; built without ``subjects`` (not bound by a host that issues) it refuses to build.
    """

    provider: ClassVar[str] = "issued"
    NEEDS_ISSUED: ClassVar[bool] = True
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"subjects": {**_NAMES, "description": "Set by the host at bind; not written in a manifest."}},
        "examples": [{"subjects": ["kit-member"]}],
    }

    def __init__(self, subjects: frozenset[str]) -> None:
        self._subjects = subjects

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        if "subjects" not in params:
            raise AuthorizeError("issued: no identities were issued; bind it through a host that issues (mas-ctl)")
        found = params["subjects"]
        return cls(found.members() if isinstance(found, SharedSubjects) else frozenset(found))

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        return Decision(True, ALLOWED) if subject in self._subjects else Decision(False, NOT_LISTED)

    def subjects(self) -> frozenset[str] | None:
        return self._subjects


class _Combine(Authorizer):
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = {
        "type": "object",
        "required": ["policies"],
        "additionalProperties": False,
        "properties": {"policies": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}},
    }

    def __init__(self, policies: list[Authorizer]) -> None:
        self._policies = policies

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        return cls([ctx.policy(name) for name in params["policies"]])

    @classmethod
    def refs(cls, params: Mapping[str, Any]) -> list[str]:
        return list(params["policies"])


class AllOf(_Combine):
    """Every named policy allows. The first denial is the answer."""

    provider: ClassVar[str] = "all"

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        for policy in self._policies:
            decision = await policy.decide(subject, claims)
            if not decision.allow:
                return decision
        return Decision(True, ALLOWED)

    def subjects(self) -> frozenset[str] | None:
        finite = [s for s in (policy.subjects() for policy in self._policies) if s is not None]
        return frozenset.intersection(*finite) if finite else None


class AnyOf(_Combine):
    """At least one named policy allows."""

    provider: ClassVar[str] = "any"

    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        for policy in self._policies:
            if (await policy.decide(subject, claims)).allow:
                return Decision(True, ALLOWED)
        return Decision(False, NOT_ALLOWED)

    def subjects(self) -> frozenset[str] | None:
        every = [policy.subjects() for policy in self._policies]
        return None if any(s is None for s in every) else frozenset().union(*every)
