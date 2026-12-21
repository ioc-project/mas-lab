#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The provider directory: declared listings, scans, failure policy, probes and the snapshot kept in a store."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from mas.library.standard.lib.object_store.memory import MemoryObjectStore
from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory, _parse
from mas.runtime.contracts.object_store import StoreUnavailable, digest_of
from mas.runtime.contracts.provider_directory import DiscoveryFailed, Listing, ScanUnsupported
from mas.runtime.reliability.provider_caps import Probe


def wild(provider: str = "p", **kw) -> Listing:
    return Listing(provider, "llm", ("*",), claim="explicit", protocol="llm_proxy", **kw)


def explicit(provider: str, *names: str) -> Listing:
    return Listing(provider, "llm", tuple(names), claim="explicit", protocol="llm_proxy")


def scanner(names):
    async def scan():
        return names

    return scan


def failing(exc: Exception):
    async def scan():
        raise exc

    return scan


def run(coro):
    return asyncio.run(coro)


def test_declare_validates_and_filters_by_sources():
    with pytest.raises(ValueError, match="kind 'bogus'"):
        StandardProviderDirectory().declare([Listing("p", "bogus", ("a",), claim="explicit")])
    manifest_only = StandardProviderDirectory(sources=("manifest",))
    manifest_only.declare([wild("w"), explicit("e", "a")])
    assert [item.provider for item in manifest_only.listings()] == ["e"]
    scan_only = StandardProviderDirectory(sources=("scan",))
    scan_only.declare([wild("w"), explicit("e", "a")])
    assert [item.provider for item in scan_only.listings()] == ["w"]


def test_add_keeps_what_is_held_and_learn_stores_scans():
    d = StandardProviderDirectory()
    d.declare([explicit("a", "x")])
    d.add([explicit("b", "y")])
    assert sorted(i.provider for i in d.listings()) == ["a", "b"]
    assert [i.provider for i in d.listings("llm")] == ["a", "b"]
    assert d.listings("tool") == ()
    d.learn(Listing("a", "llm", ("z",), claim="discovered"))
    assert d.listings("llm")[0].names == ("z",) and d.listings("llm")[0].source == "scan"
    d.learn(Listing("a", "llm", (), claim="discovered", ok=False, error="down"))
    held = [i for i in d.listings() if i.provider == "a"][0]
    assert held.names == ("z",) and not held.ok and held.error == "down"
    d.forget()
    assert d.listings() == ()


def test_refresh_scans_wildcards_and_marks_them_discovered():
    d = StandardProviderDirectory()
    d.declare([wild(), explicit("e", "k")], {"p": scanner(["b", "a", "a"]), "e": scanner(["nope"])})
    got = run(d.refresh())
    by = {i.provider: i for i in got}
    assert by["p"].names == ("a", "b") and by["p"].claim == "discovered" and by["p"].source == "scan"
    assert by["e"].names == ("k",)  # an explicit list is never scanned
    assert run(d.refresh("tool")) == ()
    # a listing that came from a scan is asked again
    d._scanners["p"] = scanner(["c"])
    assert run(d.refresh(only={"p"}))[0].names == ("c",)


def test_refresh_without_scan_source_only_restarts_the_timer():
    d = StandardProviderDirectory(sources=("manifest",))
    d.declare([explicit("e", "k")])
    assert run(d.refresh())[0].names == ("k",)


def test_scan_unsupported_leaves_the_wildcard():
    d = StandardProviderDirectory()
    d.declare([wild()], {"p": failing(ScanUnsupported("no listing"))})
    assert run(d.refresh())[0].names == ("*",)


def test_failed_first_scan_of_a_wildcard_is_loud_and_keep_last_marks_not_ok():
    d = StandardProviderDirectory()
    d.declare([wild()], {"p": failing(RuntimeError("boom"))})
    with pytest.raises(DiscoveryFailed):
        run(d.refresh())
    d2 = StandardProviderDirectory()
    d2.declare([wild()], {"p": scanner(["a"])})
    run(d2.refresh())
    d2._scanners["p"] = failing(RuntimeError(""))
    got = run(d2.refresh())
    assert got[0].names == ("a",) and not got[0].ok and "RuntimeError" in got[0].error


def test_failed_scan_drops_names_when_on_failure_is_drop():
    d = StandardProviderDirectory(on_failure="drop")
    d.declare([wild()], {"p": scanner(["a"])})
    run(d.refresh())
    d._scanners["p"] = failing(RuntimeError("down"))
    got = run(d.refresh())
    assert got[0].names == () and not got[0].ok


def test_a_slow_scan_times_out():
    async def slow():
        await asyncio.sleep(5)
        return ["x"]

    d = StandardProviderDirectory(timeout_s=0.01)
    d.declare([wild()], {"p": slow})
    with pytest.raises(DiscoveryFailed):
        run(d.refresh())


def test_due_follows_the_timer_and_ttl_of_scanned_listings():
    now = [100.0]
    d = StandardProviderDirectory(ttl_s=10, clock_fn=lambda: now[0])
    d.declare([wild(), explicit("e", "a")])
    assert not d.due()
    now[0] = 111.0
    assert d.due()  # the wildcard listing took the directory ttl
    d2 = StandardProviderDirectory(clock_fn=lambda: now[0])
    d2.declare([wild(ttl_s=5)])
    now[0] = 120.0
    assert d2.due()


def test_probe_marks_providers_down_and_clears_the_mark():
    state = {"ok": False}

    async def check():
        return Probe(ok=state["ok"], error="" if state["ok"] else "refused")

    d = StandardProviderDirectory()
    d.declare([explicit("a", "x"), explicit("b", "y")], probes={"a": check})
    assert run(d.probe()) == {"a": False}
    item = [i for i in d.listings() if i.provider == "a"][0]
    assert not item.ok and item.error == "probe: refused" and item.names == ("x",)
    state["ok"] = True
    assert run(d.probe("llm")) == {"a": True}
    item = [i for i in d.listings() if i.provider == "a"][0]
    assert item.ok and item.error == ""
    assert run(d.probe("tool")) == {}


def test_snapshot_round_trip_and_key():
    d = StandardProviderDirectory()
    d.declare([explicit("a", "x")])
    blob = d.snapshot()
    other = StandardProviderDirectory()
    other.restore(blob)
    assert other.listings()[0].names == ("x",) and other.listings()[0].source == "snapshot"
    assert other.snapshot_key() == digest_of(other.snapshot())
    for bad in (b"not json", b'{"format": 9, "listings": []}', b'{"format": 1}', b'{"format":1,"listings":[{"x":1}]}'):
        with pytest.raises(ValueError, match="not a provider directory snapshot"):
            _parse(bad)


def test_store_keeps_the_last_scan_for_a_provider_that_is_down_at_start():
    store = MemoryObjectStore()
    first = StandardProviderDirectory(store=store)
    first.declare([wild()], {"p": scanner(["a", "b"])})
    run(first.refresh())
    assert store.get_ref("provider_directory/latest")
    second = StandardProviderDirectory(store=store)
    second.declare([wild()], {"p": failing(RuntimeError("down"))})
    got = run(second.refresh())
    assert got[0].names == ("a", "b") and not got[0].ok and got[0].source == "snapshot"


def test_unreadable_or_corrupt_cache_is_logged_and_ignored(caplog):
    class Broken(MemoryObjectStore):
        def get_ref(self, name):
            raise StoreUnavailable("gone")

        def set_ref(self, name, key):
            raise StoreUnavailable("gone")

    d = StandardProviderDirectory(store=Broken())
    d.declare([wild()], {"p": scanner(["a"])})
    with caplog.at_level(logging.WARNING):
        assert run(d.refresh())[0].names == ("a",)
    assert "unreadable" in caplog.text and "not saved" in caplog.text

    corrupt = MemoryObjectStore()
    corrupt.set_ref("provider_directory/latest", corrupt.put(b"garbage"))
    d2 = StandardProviderDirectory(store=corrupt)
    d2.declare([wild()], {"p": scanner(["a"])})
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        run(d2.refresh())
    assert "ignored" in caplog.text


def test_empty_cache_reference_is_harmless():
    store = MemoryObjectStore()
    d = StandardProviderDirectory(store=store)
    d.declare([wild()], {"p": scanner(["a"])})
    assert run(d.refresh())[0].names == ("a",)


def test_from_spec_builds_a_store_from_cache_or_binding(tmp_path: Path):
    d = StandardProviderDirectory.from_spec({"cache": str(tmp_path / "c"), "ref": "r/x", "timeout_s": 3, "ttl_s": 7})
    assert d._store is not None and d._ref == "r/x" and d.timeout_s == 3.0 and d.ttl_s == 7
    assert StandardProviderDirectory.from_spec({})._store is None
