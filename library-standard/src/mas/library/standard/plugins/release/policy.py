#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The release policy contract: one decision about one thing that is about to leave this agent.

A ``release_policy`` plugin answers one question about a :class:`Candidate`: may it be released? The candidate is a
frozen copy of what leaves (the reply to a caller, or a message this side sends on its own, such as a push), with who it
goes to and where, so a policy decides on what the wire will carry and on nothing the agent can still change. The
answer is a :class:`~mas.library.standard.lib.authorize.Decision`: allow or deny, and a closed value-free ``code``.

The ``release`` layer builds the policy from the ``{plugin, params}`` of its row, asks it for every exchange, and
treats a timeout, an exception and an invalid answer as a refusal. A policy never edits what it judges.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Self

from mas.library.standard.lib.authorize import Decision
from mas.library.standard.lib.identity.rules import validate

PLUGIN_TYPE = "release_policy"

__all__ = ["Candidate", "Decision", "Outcome", "PLUGIN_TYPE", "ReleaseError", "ReleasePolicy", "build", "lookup"]


class ReleaseError(ValueError):
    """A release policy that cannot be built. The text names the plugin and the parameter, never a value."""


@dataclass(frozen=True)
class Candidate:
    """An immutable snapshot of what is about to leave.

    ``payload`` and ``metadata`` are bytes (the reply as the wire will carry it; the request's own namespaced
    metadata as JSON), not live objects. ``recipient`` is the verified caller of an ``in`` exchange, or empty when no
    layer verified one; ``destination`` is where an ``out`` message goes. Neither is read from what the caller wrote.

    ``authorized`` says the ``authorize`` policy of the layer (an ``Authorization`` row: a list, the keys the schemes
    issued, a team read at each decision) allows this recipient to receive what a release policy would block. It is
    False when the layer names no such policy, when there is no recipient, and when that policy fails or is slow.
    """

    agent_id: str
    recipient: str
    destination: str
    operation: str
    direction: str
    task_id: str
    context_id: str
    payload: bytes
    metadata: bytes = b""
    authorized: bool = False


@dataclass(frozen=True)
class Outcome:
    """What became of one candidate. ``payload`` is the content only when it was allowed: a consumer that shows what an
    agent said can read this instead of the raw events of the run, which may hold what was refused.

    ``status`` is ``allowed``, ``denied``, ``timeout``, ``cancelled``, ``closed`` or ``error``. This says the content
    was authorized, not that the network delivered it.
    """

    agent_id: str
    recipient: str
    task_id: str
    context_id: str
    operation: str
    direction: str
    status: str
    payload: bytes | None


class ReleasePolicy(ABC):
    """One policy. ``PARAMS_SCHEMA`` is the JSON Schema of its ``params``."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]

    @classmethod
    @abstractmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        """Build from params that already fit ``PARAMS_SCHEMA``. Raise :class:`ReleaseError` when they do not work."""

    @abstractmethod
    async def decide(self, candidate: Candidate) -> Decision:
        """May ``candidate`` leave? Decide without changing it."""

    def on_release(self, outcome: Outcome) -> None:
        """Told the final outcome of each candidate, content only when allowed. Optional; a failure here changes
        nothing about the decision."""
        return None

    async def aclose(self) -> None:
        """Release what the policy holds when the layer stops. Nothing by default."""
        return None


def lookup(name: str) -> type[ReleasePolicy] | None:
    """The ``release_policy`` plugin class named ``name`` (a URN or shortcut), or ``None``."""
    from mas.runtime.registry import PluginUnavailable, get_registry

    info = get_registry().resolve_by_type(PLUGIN_TYPE, name)
    if info is None:
        return None
    try:
        return info.load_class()
    except (PluginUnavailable, ImportError):
        return None


def build(policy: Mapping[str, Any], *, plugins: Mapping[str, type[ReleasePolicy]] | None = None) -> ReleasePolicy:
    """The policy a row names: ``{plugin: <name>, params: {...}}``.

    A plugin that is not installed, params that do not fit its schema and an unknown key are :class:`ReleaseError`.
    ``plugins`` offers classes by name before the registry (a test, an embedder).
    """
    if not isinstance(policy, Mapping):
        raise ReleaseError("policy is a map {plugin, params}")
    unknown = set(policy) - {"plugin", "params"}
    if unknown:
        raise ReleaseError(f"policy: unknown key {sorted(str(k) for k in unknown)[0]!r}")
    name = str(policy.get("plugin") or "").strip()
    if not name:
        raise ReleaseError("policy names no plugin")
    cls = plugins[name] if plugins is not None and name in plugins else lookup(name)
    if cls is None:
        raise ReleaseError(f"policy {name!r} is not an installed release_policy plugin")
    params = policy.get("params") or {}
    if not isinstance(params, Mapping):
        raise ReleaseError(f"policy {name!r}: params is a map")
    if problems := validate(dict(params), cls.PARAMS_SCHEMA):
        raise ReleaseError(f"policy {name!r}: params {problems[0]}")
    return cls.from_spec(dict(params))
