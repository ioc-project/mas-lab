#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Process listing cache for mas-ctl library. Same idea as model discovery and tools/list."""

from __future__ import annotations

import logging
import time
from typing import Any

from mas.runtime.catalog.errors import CatalogError, Unsupported
from mas.runtime.catalog.types import ListPage

logger = logging.getLogger(__name__)

# (library_id, kind, query, cursor, caller) -> (expires_monotonic, page)
_PAGES: dict[tuple[str, str, str, str, str], tuple[float, ListPage]] = {}
_FAILED: set[tuple[str, str, str, str, str]] = set()
_WARNED: set[str] = set()


def listing_key(
    library_id: str,
    kind: str,
    *,
    query: str | None = None,
    cursor: str | None = None,
    caller: str = "",
) -> tuple[str, str, str, str, str]:
    return (library_id, kind, query or "", cursor or "", caller or "")


def get_cached(key: tuple[str, str, str, str, str]) -> ListPage | None:
    item = _PAGES.get(key)
    if item is None:
        return None
    expires, page = item
    if expires and expires < time.monotonic():
        _PAGES.pop(key, None)
        return None
    return page


def store_cached(key: tuple[str, str, str, str, str], page: ListPage, *, ttl_ms: int | None) -> None:
    if ttl_ms is not None and int(ttl_ms) <= 0:
        return
    ttl = 60_000 if ttl_ms is None else int(ttl_ms)
    expires = time.monotonic() + ttl / 1000.0
    _PAGES[key] = (expires, page)


def invalidate(library_id: str | None = None) -> None:
    if library_id is None:
        _PAGES.clear()
        _FAILED.clear()
        _WARNED.clear()
        return
    drop = [key for key in _PAGES if key[0] == library_id]
    for key in drop:
        _PAGES.pop(key, None)
    _FAILED.difference_update({key for key in _FAILED if key[0] == library_id})


def mark_failed(key: tuple[str, str, str, str, str]) -> None:
    _FAILED.add(key)


def was_failed(key: tuple[str, str, str, str, str]) -> bool:
    return key in _FAILED


def warn_once(library_id: str, message: str) -> None:
    if library_id in _WARNED:
        return
    _WARNED.add(library_id)
    logger.warning("%s", message)


def list_with_cache(
    library_id: str,
    kind: str,
    lister: Any,
    *,
    query: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    ttl_ms: int | None = None,
    caller: str = "",
    cache_scope: str = "public",
) -> ListPage:
    """Call *lister.list* once per key per process; a failure logs once and returns empty."""
    private = (cache_scope or "public") == "private"
    if private and not caller:
        ttl_ms = 0
        key_caller = ""
    else:
        key_caller = caller if private else ""
    key = listing_key(library_id, kind, query=query, cursor=cursor, caller=key_caller)
    cached = get_cached(key)
    if cached is not None:
        return cached
    if was_failed(key):
        return ListPage()
    try:
        page = lister.list(kind, query=query, cursor=cursor, limit=limit)
    except Unsupported:
        raise
    except CatalogError as exc:
        mark_failed(key)
        warn_once(library_id, f"artifact library {library_id!r}: listing failed ({exc}); using explicit entries only")
        return ListPage()
    store_cached(key, page, ttl_ms=ttl_ms)
    return page
