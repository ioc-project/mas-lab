#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The route table conformance kit.

A route table answers "which providers serve this name, best first" from listings. It is built once and read at every
call, so the answer must be a pure read of memory, ordered by priority and then by declaration (never by hash order),
refuse two providers at one priority instead of choosing, rank explicit over discovered over local with no
configuration, name no route for a name nobody serves, and carry a version that moves exactly when its content does.
Run the kit from the command line, ``mas-ctl verify --plugin route_table standard``, or in pytest::

    class TestMyTable(RouteTableConformance):
        plugin_class = MyTable
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import jsonschema
import pytest
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import CAPABILITY_NAMES, RouteConflict, Unclaimed
from mas.testkit.contracts.base import make_registry, run_all

INVARIANTS, invariant = make_registry()


class CountedNames(tuple):
    """The names of a listing, counting how often they are read: a table that goes back to its listings at ``resolve``
    time (to scan again, to rebuild) shows it here."""

    reads = 0

    def __iter__(self):  # noqa: ANN204
        type(self).reads += 1
        return super().__iter__()


def listing(
    provider: str, names: tuple[str, ...], claim: str = "explicit", *, kind: str = "tool", **more: Any
) -> Listing:
    return Listing(provider=provider, kind=kind, names=names, claim=claim, **more)


@dataclass
class RouteTableSubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        if self.params is not None:
            return [self.params]
        return [dict(e) for e in self.schema().get("examples") or [{}]]

    def table(self, params: dict[str, Any] | None = None) -> Any:
        return self.cls().from_spec(params if params is not None else (self.examples()[0]))


def _providers(index: Any, kind: str, name: str) -> list[str]:
    return [r.provider for r in index.resolve(kind, name)]


@invariant(
    "RT-01",
    "It declares a valid JSON Schema for an object, its examples fit, a parameter nothing reads is "
    "refused, and it declares its capabilities.",
)
def _declares(s: RouteTableSubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"
        assert not jsonschema.Draft7Validator(schema).is_valid({**params, "__nope__": 1}), (
            "it accepts a parameter nothing reads"
        )
        caps = s.table(params).CAPABILITIES
        assert set(caps) == set(CAPABILITY_NAMES) and all(isinstance(v, bool) for v in caps.values()), (
            f"CAPABILITIES is {caps!r}, not booleans for {CAPABILITY_NAMES}"
        )


@invariant(
    "RT-02", "resolve() is a read of memory: the same answer every time, and it does not go back to the listings."
)
def _pure(s: RouteTableSubject) -> None:
    CountedNames.reads = 0
    listings = [listing("a", CountedNames(("x", "y"))), listing("b", CountedNames(("x",)), "discovered")]
    index = s.table().build(listings)
    built = CountedNames.reads
    first = [index.resolve("tool", n) for n in ("x", "y", "z")]
    for _ in range(3):
        assert [index.resolve("tool", n) for n in ("x", "y", "z")] == first, "resolve() answered differently twice"
    assert CountedNames.reads == built, "resolve() read the listings again"


@invariant(
    "RT-03",
    "Routes are ordered by priority, highest first, then by the order the listings were given; never by hash order.",
)
def _ordered(s: RouteTableSubject) -> None:
    names = [f"p{i}" for i in range(12)]
    ordered = s.table().build([listing(p, ("x",), priority=100 - i) for i, p in enumerate(names)])
    assert _providers(ordered, "tool", "x") == names, "routes of different priority are not best first"
    flipped = s.table().build([listing(p, ("x",), priority=100 - i) for i, p in reversed(list(enumerate(names)))])
    assert _providers(flipped, "tool", "x") == names, "the order of the listings changed the order of the priorities"
    low_first = s.table().build([listing("low", ("y",), priority=1), listing("high", ("y",), priority=9)])
    assert _providers(low_first, "tool", "y") == ["high", "low"], "declaration order beat priority"


@invariant(
    "RT-04", "Two different providers at one priority for one name are a RouteConflict naming both; nothing is chosen."
)
def _ties(s: RouteTableSubject) -> None:
    try:
        s.table().build([listing("a", ("x",), priority=7), listing("b", ("x",), priority=7)])
    except RouteConflict as conflict:
        assert {conflict.first, conflict.second} == {"a", "b"} and conflict.name == "x", (
            f"it names {conflict.first}, {conflict.second}"
        )
        assert "a" in str(conflict) and "b" in str(conflict), "the message does not name both providers"
    else:
        raise AssertionError("two providers at one priority were both accepted")
    once = s.table().build([listing("a", ("x", "x"), priority=7), listing("a", ("x",), "discovered", priority=7)])
    assert _providers(once, "tool", "x") == ["a"], "one provider claiming a name twice is not one route"


@invariant("RT-05", "With no configuration an explicit claim ranks above a discovered one, above the local fallback.")
def _defaults(s: RouteTableSubject) -> None:
    index = s.table().build(
        [
            listing("local", ("x",), "local"),
            listing("found", ("x",), "discovered"),
            listing("listed", ("x",), "explicit"),
        ]
    )
    assert _providers(index, "tool", "x") == ["listed", "found", "local"], (
        "explicit, discovered, local is not the default order"
    )
    assert [r.priority for r in index.resolve("tool", "x")] == sorted(
        (r.priority for r in index.resolve("tool", "x")), reverse=True
    )
    own = s.table().build([listing("listed", ("x",)), listing("pinned", ("x",), "discovered", priority=10**6)])
    assert _providers(own, "tool", "x")[0] == "pinned", (
        "a listing's own priority did not win over the default of its claim"
    )


@invariant(
    "RT-06", "A name nobody serves resolves to (); Unclaimed is raised only for a name the host requires, naming it."
)
def _unknown(s: RouteTableSubject) -> None:
    index = s.table().build([listing("a", ("x",))], required=[("tool", "x")])
    assert index.resolve("tool", "ghost") == () and index.resolve("llm", "x") == (), "an unknown name resolved"
    assert index.names("tool") == ("x",) and index.names("llm") == (), "names() is not what is served"
    try:
        s.table().build([listing("a", ("x",))], required=[("tool", "x"), ("tool", "ghost")])
    except Unclaimed as exc:
        assert exc.names == ("ghost",) and exc.kind == "tool", f"it names {exc.names}"
    else:
        raise AssertionError("a required name nobody serves was accepted")


@invariant("RT-07", "version moves when a route (or the order of routes) moves and in no other case.")
def _version(s: RouteTableSubject) -> None:
    base = [listing("a", ("x",)), listing("b", ("x",), "discovered")]
    v = s.table().build(base).version
    assert v == s.table().build(list(base)).version, "the same listings gave two versions"
    same = [replace(item, source="scan", fetched_at=99.0, ok=False, error="down") for item in base]
    assert s.table().build(same).version == v, "a fact that is not a route (time, scan state) moved the version"
    assert s.table().build([*base, listing("c", ("y",))]).version != v, "a new route did not move the version"
    assert s.table().build([base[0], replace(base[1], priority=1)]).version != v, (
        "a changed priority did not move the version"
    )
    assert s.table().build([base[0], replace(base[1], target="tool:other")]).version != v, (
        "a changed target did not move the version"
    )


@invariant(
    "RT-08",
    "A wildcard claim serves the names nobody serves exactly, after the exact routes; a table that "
    "does not declare wildcards refuses it.",
)
def _wildcard(s: RouteTableSubject) -> None:
    table = s.table()
    listings = [listing("any", ("*",), "discovered"), listing("exact", ("x",), "explicit")]
    if not table.CAPABILITIES.get("wildcard"):
        try:
            table.build(listings)
        except ValueError:
            return
        raise AssertionError("it declares wildcard: false and accepted a wildcard claim")
    index = table.build(listings)
    assert _providers(index, "tool", "x") == ["exact", "any"], "the exact route is not before the wildcard"
    assert _providers(index, "tool", "never-heard-of") == ["any"], "the wildcard does not serve an unknown name"
    assert "*" not in index.names("tool"), "a wildcard is listed as a name"


def subject_for(cls: type, plugin_name: str, params: dict) -> RouteTableSubject:
    return RouteTableSubject(lambda: cls, plugin_name, params or None)


def run_invariants(subject: RouteTableSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class RouteTableConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> RouteTableSubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return RouteTableSubject(lambda: cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
