#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The routing state of a run: which directory snapshot and which route table version routed it, and how to get it back.

A :class:`RouteState` holds a provider directory and a route table (the contracts, no plugin) and the index built from
the directory's listings. ``announce`` says what the run is routed by:

* the directory's snapshot goes to an ``object_store`` as a blob (its key is the sha256 of the bytes),
* the record ``{"snapshot_key", "route_table_version", "listings"}`` is published as the event ``routing_snapshot``
  (an additive line of ``events.jsonl``) and kept in the :class:`RoutingLog` of the run, which the run folder
  writes into ``result.json`` (field ``routing``) together with the blobs.

``restore`` is the replay: it takes the blob the record names, restores the directory from it with no call to any
provider (no scan), builds the index again and checks that its ``version`` is the recorded one. A table whose
priorities changed since the run builds another version and is refused (:class:`RouteStateMismatch`) instead of routing
a replay differently.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts.object_store import ObjectStoreContract, ObjectStoreError, digest_of
from mas.runtime.contracts.provider_directory import ProviderDirectoryContract
from mas.runtime.contracts.route_table import RouteIndex, RouteTableContract

EVENT = "routing_snapshot"


class RouteStateMismatch(ValueError):
    """The recorded routing cannot be restored: the blob is missing, or the table builds another version."""


@dataclass(frozen=True)
class Announced:
    """One routing state a run was routed by: its record and the snapshot bytes the record names."""

    record: dict[str, Any]
    blob: bytes


class RoutingLog:
    """The states announced for one run, in order. A run owns one (the run folder of ``mas-ctl``), so two runs of a
    process never see each other's."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: list[Announced] = []

    def add(self, record: dict[str, Any], blob: bytes) -> bool:
        """Keep a state; ``False`` (nothing added) when it is the one the log ended with."""
        with self._lock:
            if self._states and self._states[-1].record == record:
                return False
            self._states.append(Announced(record, blob))
            return True

    def states(self) -> tuple[Announced, ...]:
        with self._lock:
            return tuple(self._states)


_CURRENT: ContextVar[RoutingLog | None] = ContextVar("mas_routing_log", default=None)


def bind(log: RoutingLog) -> Token[RoutingLog | None]:
    """Make *log* the one the routing states of this context are announced to (a run binds its own)."""
    return _CURRENT.set(log)


def unbind(token: Token[RoutingLog | None]) -> None:
    _CURRENT.reset(token)


def current() -> RoutingLog | None:
    """The log of the run in this context, or ``None`` (a state announced then is an event only)."""
    return _CURRENT.get()


class RouteState:
    def __init__(
        self, directory: ProviderDirectoryContract, table: RouteTableContract, *, log: RoutingLog | None = None
    ) -> None:
        self.directory, self.table = directory, table
        self._log = log  # else the log of the run this state is announced in (:func:`current`)
        self._index: RouteIndex | None = None

    @property
    def index(self) -> RouteIndex:
        if self._index is None:
            raise RuntimeError("the route state is not built: call build() or restore() first")
        return self._index

    def build(self, required: Iterable[tuple[str, str]] = ()) -> RouteIndex:
        """The index of the directory's listings as they are now (a refresh is the caller's)."""
        self._index = self.table.build(self.directory.listings(), required)
        return self._index

    def record(self) -> dict[str, Any]:
        """What a run record keeps: the key of the directory snapshot and the version of the table built from it."""
        key = getattr(self.directory, "snapshot_key", None)
        return {
            "snapshot_key": key() if callable(key) else digest_of(self.directory.snapshot()),
            "route_table_version": self.index.version,
            "listings": len(self.directory.listings()),
        }

    def announce(self, store: ObjectStoreContract | None = None) -> dict[str, Any]:
        """Record this state for the run: the event, the list the run folder reads, and the blob in *store* if given.

        Announcing the state a run already has recorded adds nothing."""
        from mas.runtime.contracts.events import emit_to_channel, publish_event

        blob = self.directory.snapshot()
        record = self.record()
        log = self._log or current()
        if log is not None and not log.add(record, blob):
            return record
        if store is not None:
            try:
                store.put(blob)
            except ObjectStoreError:  # a store that fails never fails a run: the run folder keeps the blob too
                pass
        event = {"event": EVENT, **record}
        publish_event(event)
        emit_to_channel(event)
        return record

    def restore(self, record: dict[str, Any], store: ObjectStoreContract) -> RouteIndex:
        """The routing of a recorded run, from its snapshot blob; no provider is asked."""
        key = str(record.get("snapshot_key") or "")
        try:
            blob = store.get(key)
        except ObjectStoreError as exc:
            raise RouteStateMismatch(
                f"the routing snapshot {key!r} of the run record is not in the store: {exc}"
            ) from exc
        try:
            self.directory.restore(blob)
        except ValueError as exc:
            raise RouteStateMismatch(f"the routing snapshot {key!r} cannot be read: {exc}") from exc
        index = self.build()
        want = record.get("route_table_version")
        if want is not None and index.version != want:
            raise RouteStateMismatch(
                f"the route table builds version {index.version[:12]} from the snapshot, the run was routed by "
                f"{str(want)[:12]}: the table's priorities changed since the run"
            )
        return index
