#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Authorization: who may talk to me, apart from who they are.

An identity scheme proves who a caller is. An *authorizer* decides whether that caller is allowed. They are separate:
the scheme knows keys and credentials, the authorizer knows a list, a team or a rule. A policy is an ``authorizer``
plugin built from a row ``{id, provider, params}``; the rows of one ``Authorization`` infra document form a table, and a
combining provider (``all``, ``any``) names other rows by id.

The contract is two methods. ``decide`` answers one verified caller (its subject and its verified claims) with a
:class:`Decision`: allow or deny, and a closed value-free ``code``. ``subjects`` is for a check made before any claim is
known, such as a connection to a message bus: a policy that is a finite list of subjects returns it, any other policy
returns ``None``, and the connection check then admits every authenticated caller and the per-message ``decide`` rules.
``subjects`` is never a promise to allow: a subject outside it is denied by ``decide``, and one inside it may still be.

Nothing here reads the environment or a file. A host that gives a policy something to read (a team source) passes it as
``services``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, NamedTuple, Self

from mas.library.standard.lib.identity.rules import validate

PLUGIN_TYPE = "authorizer"
ALLOWED = "allowed"


class AuthorizeError(ValueError):
    """A policy table that cannot be built. The text names policies, providers and parameters, never a value."""


class Decision(NamedTuple):
    """``allow``, and why: a short code of lowercase letters, digits and ``_`` (``listed``, ``not_listed``, ...)."""

    allow: bool
    code: str


class SharedSubjects(list):
    """A list of subjects a host shares between many policies; its set is built once, however many policies read it."""

    _set: frozenset[str] | None = None

    def members(self) -> frozenset[str]:
        if self._set is None:
            self._set = frozenset(self)
        return self._set


@dataclass(frozen=True)
class Context:
    """What a provider is built with: the other policies of its table, and the handles the host provides."""

    policy: Callable[[str], Authorizer]
    services: Mapping[str, Any] = field(default_factory=dict)

    def service(self, name: str) -> Any:
        if name not in self.services:
            raise AuthorizeError(f"service {name!r} is not provided by the host")
        return self.services[name]


class Authorizer(ABC):
    """One policy. ``provider`` is the plugin name; ``PARAMS_SCHEMA`` the JSON schema of its params."""

    provider: ClassVar[str]
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    #: True for a provider that admits the subjects the host issued: the host puts them in ``params["subjects"]`` when
    #: it binds, and the provider refuses to build without them.
    NEEDS_ISSUED: ClassVar[bool] = False

    @classmethod
    @abstractmethod
    def from_spec(cls, params: Mapping[str, Any], ctx: Context) -> Self:
        """Build from params that already fit ``PARAMS_SCHEMA``. Raise :class:`AuthorizeError` when they do not work."""

    @classmethod
    def refs(cls, params: Mapping[str, Any]) -> list[str]:
        """The ids of the policies these params name (a combining provider), for checks that do not build."""
        return []

    @abstractmethod
    async def decide(self, subject: str, claims: Mapping[str, Any]) -> Decision:
        """May this verified caller talk to me? ``subject`` and ``claims`` are what the identity scheme verified."""

    def subjects(self) -> frozenset[str] | None:
        """Every subject this policy can allow, when that is a finite list; ``None`` when it is not."""
        return None


TEAM_SOURCE_TYPE = "team_source"


class TeamSource(ABC):
    """Where a team is kept: a directory, a chat tool, a file. The ``team`` provider reads it at every decision.

    ``members(team)`` answers the ids of the team's members (an unknown team has none: an empty list). It is a plain
    synchronous call (the provider runs it in a thread), idempotent, and reads no environment variable. A failure it
    raises is read as "unavailable" and denies; its text is never shown. ``PARAMS_SCHEMA`` is the JSON Schema of the
    ``source_params`` of the ``team`` row.
    """

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]

    @classmethod
    @abstractmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        """Build from params that already fit ``PARAMS_SCHEMA``."""

    @abstractmethod
    def members(self, team: str) -> list[str]:
        """The member ids of ``team``; ``[]`` when there is no such team."""


def lookup_team_source(name: str) -> type[TeamSource] | None:
    """The ``team_source`` plugin class named ``name`` (a URN or shortcut), or ``None``."""
    from mas.runtime.registry import PluginUnavailable, get_registry

    info = get_registry().resolve_by_type(TEAM_SOURCE_TYPE, name)
    if info is None:
        return None
    try:
        return info.load_class()
    except (PluginUnavailable, ImportError):
        return None


def lookup(provider: str, extra: Mapping[str, type[Authorizer]] | None = None) -> type[Authorizer] | None:
    """The provider class named ``provider``: ``extra`` first, then the ``authorizer`` plugin registry."""
    if extra is not None and provider in extra:
        return extra[provider]
    from mas.runtime.registry import PluginUnavailable, get_registry

    info = get_registry().resolve_by_type(PLUGIN_TYPE, provider)
    if info is None:
        return None
    try:
        return info.load_class()
    except (PluginUnavailable, ImportError):
        return None


def _row(table: Mapping[str, Any], policy: str) -> Mapping[str, Any]:
    row = table.get(policy)
    if not isinstance(row, Mapping):
        raise AuthorizeError(f"policy {policy!r} is not declared (known: {', '.join(sorted(table)) or 'none'})")
    return row


def build(
    authorize: Mapping[str, Any],
    *,
    services: Mapping[str, Any] | None = None,
    providers: Mapping[str, type[Authorizer]] | None = None,
) -> Authorizer:
    """The policy ``authorize["policy"]`` of the table ``authorize["policies"]`` (id to ``{provider, params}``).

    A provider that is not installed, params that do not fit, a missing id and a policy that names itself (through
    others) are :class:`AuthorizeError`.
    """
    table = authorize.get("policies") or {}
    built: dict[str, Authorizer] = {}
    path: list[str] = []

    def policy(policy_id: str) -> Authorizer:
        if policy_id in built:
            return built[policy_id]
        if policy_id in path:
            raise AuthorizeError(f"policy {policy_id!r} names itself ({' -> '.join([*path, policy_id])})")
        row = _row(table, policy_id)
        cls = lookup(str(row.get("provider") or ""), providers)
        if cls is None:
            raise AuthorizeError(
                f"policy {policy_id!r}: provider {row.get('provider')!r} is not an installed authorizer"
            )
        params = dict(row.get("params") or {})
        if problems := validate(params, cls.PARAMS_SCHEMA):
            raise AuthorizeError(f"policy {policy_id!r}: params {problems[0]}")
        path.append(policy_id)
        try:
            built[policy_id] = cls.from_spec(params, Context(policy, dict(services or {})))
        finally:
            path.pop()
        return built[policy_id]

    return policy(str(authorize.get("policy") or ""))


def problems(table: Mapping[str, Any], providers: Mapping[str, type[Authorizer]] | None = None) -> list[str]:
    """What is wrong with a table of policies, without building any: provider, params, names and loops."""
    out: list[str] = []
    refs: dict[str, list[str]] = {}
    for policy_id, row in table.items():
        cls = lookup(str(row.get("provider") or ""), providers)
        if cls is None:
            out.append(f"policy {policy_id!r}: provider {row.get('provider')!r} is not an installed authorizer")
            continue
        params = dict(row.get("params") or {})
        bad = validate(params, cls.PARAMS_SCHEMA)
        out.extend(f"policy {policy_id!r}: params {problem}" for problem in bad)
        refs[policy_id] = [] if bad else cls.refs(params)
        out.extend(
            f"policy {policy_id!r}: names {ref!r}, which is not declared" for ref in refs[policy_id] if ref not in table
        )

    def reaches_itself(start: str) -> bool:
        seen: set[str] = set()
        todo = list(refs[start])
        while todo:
            node = todo.pop()
            if node == start:
                return True
            if node not in seen and node in refs:
                seen.add(node)
                todo.extend(refs[node])
        return False

    out.extend(f"policy {policy_id!r} names itself" for policy_id in refs if reaches_itself(policy_id))
    return out
