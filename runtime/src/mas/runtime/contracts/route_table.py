#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Contract of a route table: which providers serve a name, and in what order.

A name is a model name (``llm``), a tool name (``tool``) or an agent id (``agent``). The providers that serve it are
data: a :class:`~mas.runtime.contracts.provider_directory.Listing` says what one provider claims (explicitly in the
manifest, by discovery, or as the local fallback), and a table is built from the listings once. Everything that picks a
provider for a call asks the table, so a name is resolved the same way for a model call, a tool call and a send.

``build`` returns the table of one set of listings; the plugin that builds it holds only the policy (the default
priority of each claim). ``resolve(kind, name)`` answers the :class:`Route` s of the name, best first, from memory: it
reads no clock, draws no random number and calls no provider, so two calls with the same table answer the same.
Order is the ``priority`` of the route (higher first), then the order the listings were given. Two different providers
at the same priority for one name are a :class:`RouteConflict`: the table does not choose between them.

``version`` is a hash of the content, in the order resolved: it changes when a route does and in no other case, so a run
record holding it says which table a call was routed by.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, Self, runtime_checkable

from mas.runtime.contracts.provider_directory import Listing

PLUGIN_TYPE = "route_table"

CAPABILITY_NAMES = ("wildcard",)

WILDCARD = "*"

#: What a claim is worth when its listing gives no ``priority``: explicit beats discovered beats local.
DEFAULT_PRIORITIES: Mapping[str, int] = {"explicit": 100, "discovered": 50, "local": 0}


class RouteConflict(ValueError):
    """Two different providers claim one name at the same priority; the table does not choose."""

    def __init__(self, kind: str, name: str, first: str, second: str, claim: str, message: str = "") -> None:
        self.kind, self.name, self.first, self.second, self.claim = kind, name, first, second, claim
        super().__init__(message or f"{kind} {name!r} is claimed by both {first!r} and {second!r} ({claim})")


class Unclaimed(ValueError):
    """Names the host requires to be served that no listing claims."""

    def __init__(self, kind: str, names: Iterable[str], message: str = "") -> None:
        self.kind, self.names = kind, tuple(names)
        super().__init__(message or f"{kind} names not claimed by any provider: {', '.join(map(repr, self.names))}")


@dataclass(frozen=True)
class Route:
    """One provider that serves ``name`` of ``kind``, at ``priority`` (higher is tried first)."""

    kind: str  # llm | tool | agent
    name: str
    provider: str  # the id of the provider: what dispatch uses to find it, and what a call skips once it failed
    protocol: str = ""  # a label for traces (a provider family name, local, ...); nothing dispatches on it
    target: str = ""  # the key the health layers keep state under (llm:..., tool:..., peer:...)
    priority: int = 0
    claim: str = "explicit"  # explicit | discovered | local

    @property
    def id(self) -> str:
        """The route within its name: its provider."""
        return self.provider


@runtime_checkable
class RouteIndex(Protocol):
    """The table of one set of listings. Immutable: a refresh builds another and swaps it."""

    @property
    def version(self) -> str:
        """The hash of the content: changes iff a route (or its order) changes."""

    def resolve(self, kind: str, name: str) -> tuple[Route, ...]:
        """The routes serving *name*, best first; ``()`` when none does. From memory only."""

    def names(self, kind: str) -> tuple[str, ...]:
        """Every name of *kind* some route serves, sorted (a wildcard claim is not a name)."""


@runtime_checkable
class RouteTableContract(Protocol):
    """What a caller asks of a route table plugin: build an index from listings."""

    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]]
    CAPABILITIES: ClassVar[Mapping[str, bool]]

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        """Build from the params, already checked against ``PARAMS_SCHEMA``."""

    def build(self, listings: Iterable[Listing], required: Iterable[tuple[str, str]] = ()) -> RouteIndex:
        """The index of *listings*. Raises :class:`RouteConflict`; and :class:`Unclaimed` for a ``(kind, name)`` of
        *required* that no route serves. Calls no provider."""
