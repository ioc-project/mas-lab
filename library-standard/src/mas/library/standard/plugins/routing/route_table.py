#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The standard route table: routes ordered by priority, ties between providers refused.

    route_table:
      type: standard
      params:
        priorities: {explicit: 100, discovered: 50, local: 0}   # the defaults

A listing's own ``priority`` wins over the default of its claim. So an explicit list beats a ``*`` that discovered the
name, which beats the local fallback, with no configuration; a provider that should come first says so with a number.
Two different providers at one priority for one name are a :class:`RouteConflict` at build, never a silent first-wins.
A name a lower route also serves keeps that route after the better ones: it is the next route a fallback tries.
A wildcard claim (``names: ["*"]``) serves every name of its kind that no exact route serves better.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any, ClassVar, Self

from mas.library.standard.lib.routing import wording
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import (
    DEFAULT_PRIORITIES,
    WILDCARD,
    Route,
    RouteConflict,
    Unclaimed,
)

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "priorities": {
            "type": "object",
            "additionalProperties": False,
            "description": "What a claim is worth when its listing gives no priority (higher is tried first).",
            "properties": {name: {"type": "integer"} for name in DEFAULT_PRIORITIES},
        }
    },
    "examples": [{}, {"priorities": {"explicit": 100, "discovered": 50, "local": 0}}],
}


class Routes:
    """The routes of one set of listings. Immutable; ``resolve`` is one dict read."""

    def __init__(self, exact: dict[tuple[str, str], tuple[Route, ...]], wild: dict[str, tuple[Route, ...]]) -> None:
        self._by_name = {
            key: _merged(routes, wild.get(key[0], ())) for key, routes in exact.items()
        }  # an exact name also lists the wildcards below it
        self._wild = wild
        self._names: dict[str, tuple[str, ...]] = {}
        for kind, name in sorted(exact):
            self._names[kind] = (*self._names.get(kind, ()), name)
        listed = [r for key in sorted(exact) for r in exact[key]] + [r for k in sorted(wild) for r in wild[k]]
        self._version = hashlib.sha256(
            json.dumps(
                [[r.kind, r.name, r.provider, r.protocol, r.target, r.priority, r.claim] for r in listed],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    @property
    def version(self) -> str:
        return self._version

    def resolve(self, kind: str, name: str) -> tuple[Route, ...]:
        return self._by_name.get((kind, name)) or self._wild.get(kind, ())

    def names(self, kind: str) -> tuple[str, ...]:
        return self._names.get(kind, ())


def _merged(exact: tuple[Route, ...], wild: tuple[Route, ...]) -> tuple[Route, ...]:
    """Exact routes and wildcard ones by priority, an exact route first at equal priority; a provider once."""
    seen: set[str] = set()
    out: list[Route] = []
    for route in sorted((*exact, *wild), key=lambda r: (-r.priority, r.name == WILDCARD)):
        if route.provider not in seen:
            seen.add(route.provider)
            out.append(route)
    return tuple(out)


class StandardRouteTable:
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS_SCHEMA
    CAPABILITIES: ClassVar[Mapping[str, bool]] = {"wildcard": True}

    def __init__(self, priorities: Mapping[str, int] | None = None) -> None:
        self.priorities = {**DEFAULT_PRIORITIES, **(priorities or {})}

    @classmethod
    def from_spec(cls, params: Mapping[str, Any]) -> Self:
        return cls((params or {}).get("priorities"))

    def build(self, listings: Iterable[Listing], required: Iterable[tuple[str, str]] = ()) -> Routes:
        found: dict[tuple[str, str], dict[str, Route]] = {}
        for listing in listings:
            priority = self.priorities[listing.claim] if listing.priority is None else listing.priority
            for name in dict.fromkeys(listing.names):
                route = Route(
                    listing.kind, name, listing.provider, listing.protocol, listing.target, priority, listing.claim
                )
                held = found.setdefault((listing.kind, name), {})
                if (
                    listing.provider not in held
                ):  # a provider that lists a name twice serves it once, at its first claim
                    held[listing.provider] = route
        exact: dict[tuple[str, str], tuple[Route, ...]] = {}
        wild: dict[str, tuple[Route, ...]] = {}
        for (kind, name), by_provider in found.items():
            routes = tuple(by_provider.values())
            _refuse_ties(kind, name, routes)
            ordered = tuple(sorted(routes, key=lambda r: -r.priority))
            if name == WILDCARD:
                wild[kind] = ordered
            else:
                exact[(kind, name)] = ordered
        index = Routes(exact, wild)
        missing: dict[str, list[str]] = {}
        for kind, name in required:
            if not index.resolve(kind, name):
                missing.setdefault(kind, []).append(name)
        for kind, names in missing.items():
            raise Unclaimed(kind, names, wording.unclaimed(kind, names))
        return index


def _refuse_ties(kind: str, name: str, routes: tuple[Route, ...]) -> None:
    seen: dict[int, Route] = {}
    for route in routes:
        other = seen.setdefault(route.priority, route)
        if other is not route:
            claim = route.claim
            raise RouteConflict(
                kind,
                name,
                other.provider,
                route.provider,
                claim,
                wording.conflict(kind, name, other.provider, route.provider, claim),
            )
