#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from mas.ctl.library.listing import get_cached, invalidate, list_with_cache, listing_key, store_cached
from mas.runtime.catalog.types import EntryInfo, ListPage


class _Lister:
    def __init__(self) -> None:
        self.calls = 0

    def list(self, kind: str, *, query: str | None = None, cursor: str | None = None, limit: int | None = None):
        del kind, query, cursor, limit
        self.calls += 1
        return ListPage(entries=(EntryInfo(name="pdf-tools", kind="skill"),))


def test_list_with_cache_hits_until_invalidate() -> None:
    invalidate("lib")
    lister = _Lister()
    first = list_with_cache("lib", "skill", lister, ttl_ms=60_000)
    second = list_with_cache("lib", "skill", lister, ttl_ms=60_000)
    assert first.entries[0].name == "pdf-tools"
    assert second.entries[0].name == first.entries[0].name
    assert lister.calls == 1
    invalidate("lib")
    assert get_cached(listing_key("lib", "skill")) is None
    list_with_cache("lib", "skill", lister, ttl_ms=60_000)
    assert lister.calls == 2


def test_private_listing_without_a_caller_is_not_cached() -> None:
    invalidate("lib")
    lister = _Lister()
    list_with_cache("lib", "skill", lister, ttl_ms=60_000, cache_scope="private")
    list_with_cache("lib", "skill", lister, ttl_ms=60_000, cache_scope="private")
    assert lister.calls == 2


def test_private_listing_is_keyed_by_caller() -> None:
    invalidate("lib")
    lister = _Lister()
    list_with_cache("lib", "skill", lister, ttl_ms=60_000, cache_scope="private", caller="u1")
    list_with_cache("lib", "skill", lister, ttl_ms=60_000, cache_scope="private", caller="u1")
    assert lister.calls == 1
    list_with_cache("lib", "skill", lister, ttl_ms=60_000, cache_scope="private", caller="u2")
    assert lister.calls == 2


def test_store_cached_skips_when_ttl_is_zero() -> None:
    invalidate("lib")
    store_cached(listing_key("lib", "skill"), ListPage(), ttl_ms=0)
    assert get_cached(listing_key("lib", "skill")) is None
