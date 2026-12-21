#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The standard provider directory: the manifest's listings, a scan of the wildcard claims, a snapshot of both.

    provider_directory:
      type: standard
      params:
        sources: [manifest, scan]      # what it uses; the default is both
        timeout_s: 10                  # one scan, at most
        ttl_s: 600                     # a scanned listing older than this makes ``due()`` true
        refresh_s: 60                  # a timer: ``due()`` is true every this many seconds (off unless set)
        on_failure: keep_last          # a failed scan keeps the names that were good (or: drop)
        store: {type: filesystem, params: {path: .mas/cache}}   # where the last scan is kept, as a reference
        ref: provider_directory/latest
        cache: true                    # or a folder: the workspace cache (off by default), see lib/routing/cache.py

``probe()`` asks each provider that offers a health check (``declare(..., probes=...)``) and marks its listing
``ok=False`` while the provider is down, without scanning: a timer can probe often and refresh rarely.

A listing whose names are ``["*"]`` is a wildcard claim: the provider serves whatever it says it serves, and the scan
asks it. A scanner that raises :class:`ScanUnsupported` leaves the claim a wildcard. Any other failure keeps the names
the listing last had (``keep_last``) and marks it ``ok=False``; with nothing to keep, it is a :class:`DiscoveryFailed`,
which is how a wildcard of a provider that is down at the first load fails loudly instead of serving nothing.

With a ``store``, a successful scan is saved as a blob and the reference ``ref`` is pointed at it; the first scan of a
new process starts from what that reference holds, so the last known names survive a provider that is down at start.
A store that cannot be reached never fails a run: it is logged and the directory goes on from memory.

``cache: true`` is the short form of a ``store`` in the workspace (``.mas/cache/routing``, a filesystem object store);
``cache: <folder>`` names the folder. It is off unless set. To clear it, delete the folder: files are ``<sha256>.blob``
(one snapshot each) and ``refs/provider_directory%latest.ref`` (the key of the last one).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import fields, replace
from typing import Any, ClassVar, Self

from mas.library.standard.lib.routing.cache import cache_store
from mas.runtime.contracts.object_store import ObjectStoreContract, ObjectStoreError, digest_of, new_object_store
from mas.runtime.contracts.provider_directory import (
    CLAIMS,
    KINDS,
    DiscoveryFailed,
    Listing,
    Scanner,
    ScanUnsupported,
)
from mas.runtime.contracts.route_table import WILDCARD
from mas.runtime.driver.executors import clock
from mas.runtime.reliability.provider_caps import Probe, probe_of

LOGGER = logging.getLogger(__name__)

DEFAULT_REF = "provider_directory/latest"
SNAPSHOT_FORMAT = 1

PARAMS_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sources": {
            "type": "array",
            "uniqueItems": True,
            "items": {"enum": ["manifest", "scan"]},
            "description": "manifest: the explicit lists; scan: ask the wildcard claims. Default both.",
        },
        "timeout_s": {"type": "number", "exclusiveMinimum": 0, "default": 10},
        "ttl_s": {"type": "number", "exclusiveMinimum": 0},
        "refresh_s": {
            "type": "number",
            "exclusiveMinimum": 0,
            "description": "A timer for the host: due() is true once this many seconds passed since the last refresh. "
            "Off unless set.",
        },
        "on_failure": {"enum": ["keep_last", "drop"], "default": "keep_last"},
        "store": {"type": "object", "description": "An object_store binding: {type, params}."},
        "ref": {"type": "string", "minLength": 1, "default": DEFAULT_REF},
        "cache": {
            "oneOf": [{"type": "boolean"}, {"type": "string", "minLength": 1}],
            "default": False,
            "description": "The workspace cache: true for .mas/cache/routing, or a folder. Off by default; store wins.",
        },
    },
    "examples": [
        {},
        {"sources": ["manifest"]},
        {"timeout_s": 2, "ttl_s": 60, "on_failure": "drop"},
        {"refresh_s": 30},
    ],
}

_FIELDS = tuple(f.name for f in fields(Listing) if f.name != "source")


class StandardProviderDirectory:
    PARAMS_SCHEMA: ClassVar[Mapping[str, Any]] = PARAMS_SCHEMA
    CAPABILITIES: ClassVar[Mapping[str, bool]] = {
        "manifest": True,
        "scan": True,
        "refresh": True,
        "persist": True,
        "probe": True,
    }

    def __init__(
        self,
        *,
        sources: Sequence[str] = ("manifest", "scan"),
        timeout_s: float = 10.0,
        ttl_s: float | None = None,
        on_failure: str = "keep_last",
        store: ObjectStoreContract | None = None,
        ref: str = DEFAULT_REF,
        clock_fn: Callable[[], float] | None = None,
        refresh_s: float | None = None,
    ) -> None:
        self.sources = tuple(sources)
        self.timeout_s, self.ttl_s, self.on_failure = timeout_s, ttl_s, on_failure
        self.refresh_s = refresh_s
        self._store, self._ref = store, ref
        self._now = clock_fn or clock.wall
        self._current: dict[tuple[str, str], Listing] = {}
        self._scanners: dict[str, Scanner] = {}
        self._probes: dict[str, Any] = {}
        self._ticked = self._now()  # when the timer last restarted: at declare and at the end of a refresh
        self._cached = False  # the store's reference was read once

    @classmethod
    def from_spec(cls, params: Mapping[str, Any], *, clock: Callable[[], float] | None = None) -> Self:
        p = params or {}
        return cls(
            sources=p.get("sources", ("manifest", "scan")),
            timeout_s=float(p.get("timeout_s", 10)),
            ttl_s=p.get("ttl_s"),
            refresh_s=float(p["refresh_s"]) if p.get("refresh_s") is not None else None,
            on_failure=p.get("on_failure", "keep_last"),
            store=new_object_store(p["store"]) if p.get("store") else cache_store(p.get("cache")),
            ref=p.get("ref", DEFAULT_REF),
            clock_fn=clock,
        )

    def declare(
        self,
        listings: Sequence[Listing],
        scanners: Mapping[str, Scanner] | None = None,
        probes: Mapping[str, Callable[[], Awaitable[Probe]]] | None = None,
    ) -> None:
        now = self._now()
        self._scanners = dict(scanners or {})
        self._probes = dict(probes or {})
        self._ticked = now
        self._current = {}
        for listing in listings:
            if listing.kind not in KINDS or listing.claim not in CLAIMS:
                raise ValueError(f"listing of {listing.provider!r}: kind {listing.kind!r}, claim {listing.claim!r}")
            wildcard = WILDCARD in listing.names
            if "scan" not in self.sources and wildcard or "manifest" not in self.sources and not wildcard:
                continue
            ttl = listing.ttl_s if listing.ttl_s is not None else (self.ttl_s if wildcard else None)
            self._current[(listing.provider, listing.kind)] = replace(
                listing, source="manifest", fetched_at=now, ttl_s=ttl
            )

    def add(self, listings: Sequence[Listing], scanners: Mapping[str, Scanner] | None = None) -> None:
        """Declare more listings (and how to ask them), keeping the ones the directory already holds: a host that
        learns of an endpoint after the first declaration (an LLM leaf set up by a later session)."""
        held, known = dict(self._current), dict(self._scanners)
        self.declare(listings, {**known, **(scanners or {})})
        self._current = {**held, **self._current}

    def learn(self, listing: Listing) -> None:
        """Keep the answer of a scan made out of band (a synchronous ask of the provider): the listing is stored as
        scanned now. A failed ask (``ok=False``) keeps the names the listing had, as a failed scan does."""
        key = (listing.provider, listing.kind)
        held = self._current.get(key)
        if not listing.ok and held is not None and WILDCARD not in held.names and self.on_failure == "keep_last":
            self._current[key] = replace(held, ok=False, error=listing.error)
            return
        self._current[key] = replace(listing, source="scan", fetched_at=self._now())

    def forget(self) -> None:
        """Drop every listing (a long-lived process whose endpoints changed; tests)."""
        self._current = {}

    def listings(self, kind: str | None = None) -> tuple[Listing, ...]:
        return tuple(item for item in self._current.values() if kind is None or item.kind == kind)

    def due(self) -> bool:
        now = self._now()
        if self.refresh_s is not None and now - self._ticked >= self.refresh_s:
            return True
        return any(item.ttl_s is not None and now - item.fetched_at > item.ttl_s for item in self._current.values())

    async def probe(self, kind: str | None = None) -> dict[str, bool]:
        """Ask each provider that has a health check (of *kind*, or all), each within the timeout, and answer
        ``{provider: ok}``. A provider that is down has its listing marked ``ok=False`` (its names are kept); one that
        answers again clears a failure a probe marked. It never raises and scans nothing."""
        keys = [k for k, item in self._current.items() if (kind is None or item.kind == kind) and k[0] in self._probes]
        providers = sorted({k[0] for k in keys})
        answers = await asyncio.gather(
            *(probe_of(_Probing(self._probes[p]), timeout_s=self.timeout_s) for p in providers)
        )
        outcome = dict(zip(providers, answers, strict=True))
        for key in keys:
            item, answer = self._current[key], outcome[key[0]]
            if not answer.ok:
                self._current[key] = replace(item, ok=False, error=f"probe: {answer.error or 'failed'}")
            elif item.error.startswith("probe:"):
                self._current[key] = replace(item, ok=True, error="")
        return {p: a.ok for p, a in outcome.items()}

    async def refresh(self, kind: str | None = None, *, only: Collection[str] | None = None) -> tuple[Listing, ...]:
        """Ask the scanners again; ``only`` limits it to those providers (the ones a host has just added)."""
        if "scan" in self.sources:
            self._load_cache()
            targets = [
                key
                for key, item in self._current.items()
                if (kind is None or item.kind == kind)
                and (only is None or key[0] in only)
                and key[0] in self._scanners
                and self._wants_scan(item)
            ]
            results = await asyncio.gather(*(self._scan(key) for key in targets))
            failures = [r for r in results if r is not None]
            self._save_cache()
            self._ticked = self._now()
            if failures:
                raise failures[0]
        self._ticked = self._now()
        return self.listings(kind)

    @staticmethod
    def _wants_scan(item: Listing) -> bool:
        """A listing is scanned while it is a wildcard claim or came from an earlier scan."""
        return WILDCARD in item.names or item.source in ("scan", "snapshot") and item.claim == "discovered"

    async def _scan(self, key: tuple[str, str]) -> DiscoveryFailed | None:
        item = self._current[key]
        provider = key[0]
        try:
            async with asyncio.timeout(self.timeout_s):
                names = await self._scanners[provider]()
        except ScanUnsupported:
            return None
        except Exception as exc:  # noqa: BLE001 - every failure of a scan is a failure of the listing, typed below
            return self._failed(key, item, DiscoveryFailed(provider, exc if str(exc) else type(exc).__name__))
        self._current[key] = replace(
            item,
            names=tuple(sorted(set(names))),
            claim="discovered",
            source="scan",
            fetched_at=self._now(),
            ok=True,
            error="",
        )
        return None

    def _failed(self, key: tuple[str, str], item: Listing, failure: DiscoveryFailed) -> DiscoveryFailed | None:
        """Keep what the listing last had, or drop it, as ``on_failure`` says; a wildcard never scanned is the error."""
        has_names = WILDCARD not in item.names
        if self.on_failure == "drop":
            self._current[key] = replace(item, names=(), ok=False, error=str(failure))
            return None
        if has_names:
            self._current[key] = replace(item, ok=False, error=str(failure))
            return None
        return failure

    def snapshot(self) -> bytes:
        rows = [{name: getattr(item, name) for name in _FIELDS} for item in self._current.values()]
        return json.dumps({"format": SNAPSHOT_FORMAT, "listings": rows}, sort_keys=True, separators=(",", ":")).encode()

    def restore(self, blob: bytes) -> None:
        self._current = {(row.provider, row.kind): row for row in _parse(blob)}

    def snapshot_key(self) -> str:
        """The sha256 of :meth:`snapshot`: what a run record keeps to say which directory routed it."""
        return digest_of(self.snapshot())

    def _load_cache(self) -> None:
        """Once, before the first scan: what the store's reference holds becomes what a failed scan falls back on."""
        if self._store is None or self._cached:
            return
        self._cached = True
        try:
            key = self._store.get_ref(self._ref)
            cached = self._store.get(key) if key else None
        except ObjectStoreError as exc:
            LOGGER.warning("provider directory cache %r unreadable: %s", self._ref, exc)
            return
        if cached is None:
            return
        try:
            held = {(i.provider, i.kind): i for i in _parse(cached)}
        except ValueError as exc:
            LOGGER.warning("provider directory cache %r ignored: %s", self._ref, exc)
            return
        for key, item in self._current.items():
            old = held.get(key)
            if old is not None and WILDCARD in item.names and WILDCARD not in old.names:
                self._current[key] = replace(old, source="snapshot")

    def _save_cache(self) -> None:
        if self._store is None:
            return
        try:
            self._store.set_ref(self._ref, self._store.put(self.snapshot()))
        except ObjectStoreError as exc:
            LOGGER.warning("provider directory cache %r not saved: %s", self._ref, exc)


class _Probing:
    """A probe callable as the object :func:`probe_of` takes."""

    def __init__(self, check: Callable[[], Awaitable[Probe]]) -> None:
        self.probe = check


def _parse(blob: bytes) -> list[Listing]:
    """The listings of a snapshot, marked as coming from it. ``ValueError`` for bytes that are not one."""
    try:
        data = json.loads(bytes(blob))
        if data["format"] != SNAPSHOT_FORMAT:
            raise ValueError(f"snapshot format {data['format']!r}, not {SNAPSHOT_FORMAT}")
        rows = [Listing(**{**row, "names": tuple(row["names"]), "source": "snapshot"}) for row in data["listings"]]
        if not all(isinstance(n, str) for row in rows for n in row.names):
            raise ValueError("a name is not text")
    except (KeyError, TypeError, ValueError) as exc:  # json errors are ValueErrors
        raise ValueError(f"not a provider directory snapshot: {exc}") from exc
    return rows
