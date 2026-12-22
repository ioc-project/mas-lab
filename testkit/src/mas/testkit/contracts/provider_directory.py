#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The provider directory conformance kit.

A provider directory holds what each provider serves and learns it by asking. Asking is bounded and may fail, and a
failure must not make a good listing worse; what it holds can be taken as bytes and put back with no provider asked, so
a replay routes as the run did; reading it costs no call. Run the kit from the command line,
``mas-ctl verify --plugin provider_directory standard``, or in pytest::

    class TestMyDirectory(ProviderDirectoryConformance):
        plugin_class = MyDirectory
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jsonschema
import pytest
from mas.runtime.contracts.provider_directory import CAPABILITY_NAMES, DiscoveryFailed, Listing
from mas.testkit.contracts.base import Applies, make_registry, run_all
from mas.testkit.mocks.routing import FakeProvider

INVARIANTS, invariant = make_registry()


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class ProviderDirectorySubject:
    cls: Callable[[], Any]
    name: str
    params: dict[str, Any] | None = None

    def schema(self) -> dict[str, Any]:
        return dict(self.cls().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        if self.params is not None:
            return [self.params]
        return [dict(e) for e in self.schema().get("examples") or [{}]]

    def reads(self, key: str) -> bool:
        return key in (self.schema().get("properties") or {})

    def build(self, clock: Callable[[], float] | None = None, **params: Any) -> Any:
        """A directory from the first example, with the kit's own settings for the ones its schema has."""
        base = {k: v for k, v in self.examples()[0].items() if k not in params}
        kit = {k: v for k, v in params.items() if self.reads(k)}
        return self.cls().from_spec({**base, **kit}, clock=clock)


def _listings(*providers: FakeProvider) -> list[Listing]:
    return [Listing(provider=p.provider, kind="tool", names=("*",), claim="discovered") for p in providers]


def _declared(directory: Any, *providers: FakeProvider, probes: bool = False) -> None:
    scanners = {p.provider: p.scanner() for p in providers}
    if probes:
        directory.declare(_listings(*providers), scanners, {p.provider: p.prober() for p in providers})
    else:
        directory.declare(_listings(*providers), scanners)


def _names(directory: Any, provider: str) -> tuple[str, ...]:
    return next(i for i in directory.listings() if i.provider == provider).names


@invariant(
    "PD-01",
    "It declares a valid JSON Schema for an object, its examples fit, a parameter nothing reads is "
    "refused, and it declares its capabilities.",
)
def _declares(s: ProviderDirectorySubject) -> None:
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"
        assert not jsonschema.Draft7Validator(schema).is_valid({**params, "__nope__": 1}), (
            "it accepts a parameter nothing reads"
        )
    caps = s.cls().CAPABILITIES
    assert set(caps) == set(CAPABILITY_NAMES) and all(isinstance(v, bool) for v in caps.values()), (
        f"CAPABILITIES is {caps!r}"
    )


@invariant(
    "PD-02",
    "snapshot() then restore() gives the same snapshot, and restore() asks no provider; bytes that "
    "are not a snapshot are a ValueError.",
)
def _round_trip(s: ProviderDirectorySubject) -> None:
    a, b = FakeProvider("a", ["x", "y"]), FakeProvider("b", ["y"])
    first = s.build()
    _declared(first, a, b)
    asyncio.run(first.refresh())
    blob = first.snapshot()
    assert isinstance(blob, bytes) and blob == first.snapshot(), "snapshot() is not the same bytes twice"
    second = s.build()
    _declared(second, a, b)
    before = a.reached + b.reached
    second.restore(blob)
    assert a.reached + b.reached == before, "restore() asked a provider"
    assert second.snapshot() == blob, "a restored directory does not snapshot as the original did"
    assert [(i.provider, i.names) for i in second.listings()] == [(i.provider, i.names) for i in first.listings()]
    for junk in (b"", b"not json", b"{}", b"[1]", b'{"format": 99, "listings": []}'):
        try:
            second.restore(junk)
        except ValueError:
            continue
        raise AssertionError(f"restore({junk!r}) accepted bytes that are not a snapshot")
    assert second.snapshot() == blob, "a refused restore changed what the directory holds"


@invariant(
    "PD-03",
    "A scan that fails keeps the names that were good and marks the listing not ok; a wildcard "
    "never scanned is a DiscoveryFailed.",
)
def _keep_last(s: ProviderDirectorySubject) -> None:
    p = FakeProvider("p", ["x", "y"])
    directory = s.build(on_failure="keep_last")
    _declared(directory, p)
    try:
        p.fail = "scan"
        asyncio.run(directory.refresh())
    except DiscoveryFailed as exc:
        assert exc.provider == "p", f"it names {exc.provider!r}"
    else:
        raise AssertionError("a wildcard that was never scanned failed to scan and nothing was raised")
    p.fail = ""
    asyncio.run(directory.refresh())
    assert _names(directory, "p") == ("x", "y")
    p.fail = "scan"
    asyncio.run(directory.refresh())
    item = next(i for i in directory.listings() if i.provider == "p")
    assert item.names == ("x", "y"), "a failed scan emptied a good listing"
    assert item.ok is False and item.error, "a failed scan did not mark the listing not ok, with the reason"
    p.fail = ""
    asyncio.run(directory.refresh())
    assert next(i for i in directory.listings() if i.provider == "p").ok is True, (
        "a good scan did not clear the failure"
    )


@invariant(
    "PD-04",
    "Staleness is read from the clock it was given: due() is false inside the ttl and true after "
    "it, and a scan resets it.",
)
def _ttl(s: ProviderDirectorySubject) -> None:
    clock, p = Clock(), FakeProvider("p", ["x"])
    directory = s.build(clock=clock, ttl_s=60)
    _declared(directory, p)
    assert directory.due() is False, "a new listing is already due"
    clock.now += 59
    assert directory.due() is False, "due() before the ttl"
    clock.now += 2
    assert directory.due() is True, "due() did not follow the clock past the ttl"
    asyncio.run(directory.refresh())
    assert directory.due() is False, "a refresh did not reset the ttl"


@invariant(
    "PD-05",
    "A scan that never answers is cut at the timeout: refresh() returns (or raises DiscoveryFailed) within a bound.",
)
def _timeout(s: ProviderDirectorySubject) -> None:
    p = FakeProvider("p", ["x"])
    directory = s.build(timeout_s=0.05, on_failure="keep_last")
    _declared(directory, p)
    asyncio.run(directory.refresh())
    p.fail = "hang"

    async def bounded() -> None:
        try:
            await asyncio.wait_for(directory.refresh(), 2.0)
        except DiscoveryFailed:
            pass

    asyncio.run(bounded())
    assert _names(directory, "p") == ("x",), "a scan that timed out lost the good names"


@invariant("PD-06", "Reading is memory only: listings(), due() and snapshot() reach no provider.")
def _memory_only(s: ProviderDirectorySubject) -> None:
    p = FakeProvider("p", ["x"])
    directory = s.build()
    _declared(directory, p)
    asyncio.run(directory.refresh())
    reached = p.reached
    for _ in range(3):
        directory.listings()
        directory.listings("tool")
        directory.due()
        directory.snapshot()
    assert p.reached == reached, "a read reached the provider"


@invariant("PD-07", "A provider that cannot list its names stays a wildcard claim, ok, and refresh() raises nothing.")
def _unsupported(s: ProviderDirectorySubject) -> None:
    p = FakeProvider("p", ["x"], fail="unsupported")
    directory = s.build()
    _declared(directory, p)
    asyncio.run(directory.refresh())
    item = directory.listings()[0]
    assert item.names == ("*",) and item.ok, f"an unsupported scan left {item.names!r}, ok={item.ok}"


@invariant(
    "PD-08", "A scan's names are a set: sorted and without repeats, so the order a provider answers in changes nothing."
)
def _deterministic(s: ProviderDirectorySubject) -> None:
    snaps = []
    for answer in (["b", "a", "b", "c"], ["c", "b", "a"]):
        directory = s.build(clock=Clock())
        p = FakeProvider("p", answer)
        _declared(directory, p)
        asyncio.run(directory.refresh())
        assert _names(directory, "p") == ("a", "b", "c"), f"{answer} gave {_names(directory, 'p')}"
        snaps.append(directory.snapshot())
    assert snaps[0] == snaps[1], "two scans with the same names did not give the same snapshot"


@invariant(
    "PD-09",
    "A refresh timer, when it has one, is read from the clock it was given: due() is false inside refresh_s, true "
    "after it with no ttl set, and a refresh restarts it; with no refresh_s it is never due on time alone.",
)
def _timer(s: ProviderDirectorySubject) -> None:
    clock, p = Clock(), FakeProvider("p", ["x"])
    off = s.build(clock=clock)
    _declared(off, p)
    clock.now += 10_000
    assert off.due() is False, "with no refresh_s a directory is due on time alone"
    clock = Clock()
    directory = s.build(clock=clock, refresh_s=30)
    _declared(directory, p)
    assert directory.due() is False, "a new directory is already due"
    clock.now += 29
    assert directory.due() is False, "due() before refresh_s"
    clock.now += 2
    assert directory.due() is True, "due() did not follow the clock past refresh_s"
    asyncio.run(directory.refresh())
    assert directory.due() is False, "a refresh did not restart the timer"
    reached = p.reached
    directory.due()
    assert p.reached == reached, "due() reached a provider"


@invariant(
    "PD-10",
    "probe() marks a provider that is down not ok and keeps its names, scans nothing, never raises, and a provider "
    "that answers again is ok again.",
)
def _probe(s: ProviderDirectorySubject) -> None:
    a, b = FakeProvider("a", ["x"]), FakeProvider("b", ["y"])
    directory = s.build()
    _declared(directory, a, b, probes=True)
    asyncio.run(directory.refresh())
    scans = a.scans + b.scans
    b.up = False
    answer = asyncio.run(directory.probe())
    assert answer == {"a": True, "b": False}, f"probe() answered {answer!r}"
    assert a.scans + b.scans == scans, "probe() scanned a provider"
    down = next(i for i in directory.listings() if i.provider == "b")
    assert down.ok is False and down.error and down.names == ("y",), (
        f"a provider that is down is {down.ok}/{down.error!r}/{down.names!r}, not not-ok with its names kept"
    )
    assert next(i for i in directory.listings() if i.provider == "a").ok is True, "a live provider was marked down"
    b.up = True
    asyncio.run(directory.probe())
    assert next(i for i in directory.listings() if i.provider == "b").ok is True, (
        "a provider that is back is still down"
    )
    hang = FakeProvider("h", ["z"])

    async def never() -> Any:
        await asyncio.sleep(3600)

    quick = s.build(timeout_s=0.05)
    quick.declare(_listings(hang), {"h": hang.scanner()}, {"h": never})
    got = asyncio.run(asyncio.wait_for(quick.probe(), 2.0))
    assert got == {"h": False}, f"a probe that never answers gave {got!r}"


def subject_for(cls: type, plugin_name: str, params: dict) -> ProviderDirectorySubject:
    return ProviderDirectorySubject(lambda: cls, plugin_name, params or None)


def declared(s: ProviderDirectorySubject) -> set[str]:
    """The optional features the directory declares: the settings its schema has and the capabilities it states."""
    found = {name for name in ("ttl_s", "timeout_s", "refresh_s") if s.reads(name)}
    if s.cls().CAPABILITIES.get("probe"):
        found.add("probe")
    return found


def run_invariants(subject: ProviderDirectorySubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("provider_directory", declared(subject)))


class ProviderDirectoryConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> ProviderDirectorySubject:
        assert self.plugin_class is not None, "set plugin_class"
        cls = self.plugin_class
        return ProviderDirectorySubject(lambda: cls, self.plugin_name or cls.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("provider_directory", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
