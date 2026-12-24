#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kind-agnostic catalog contracts. No I/O. Plugins implement these."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from mas.runtime.catalog.selector import Selector
from mas.runtime.catalog.types import EntryInfo, ListPage, Resolved

BUNDLE_PATH = "*"


@runtime_checkable
class CatalogSource(Protocol):
    """How to reach a source: list, resolve, fetch bytes, cheap change check."""

    def list(
        self,
        kind: str,
        *,
        query: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> ListPage:
        """Search-first listing. Enumerate only when the source cannot search."""
        ...

    def resolve(self, kind: str, name: str, selector: Selector) -> Resolved:
        """Pick one version. Digest is computed or checked locally by the caller."""
        ...

    def fetch(self, resolved: Resolved, path: str) -> bytes:
        """Raw bytes of one path, streamed and size-capped by the plugin."""
        ...

    def changed(self, resolved: Resolved) -> bool:
        """Cheap check (etag / HEAD / tag). True means the cache is stale."""
        ...


@runtime_checkable
class ArtifactFormat(Protocol):
    """What a fetched tree is: parse, validate, entry metadata."""

    name: str

    def inspect(self, root: Path) -> EntryInfo:
        """Read metadata from an unpacked tree. Raise if the tree is not this format."""
        ...


@runtime_checkable
class BundleCodec(Protocol):
    """How bytes become a tree."""

    name: str

    def unpack(
        self,
        data: bytes,
        dest: Path,
        *,
        max_file_bytes: int,
        max_bundle_bytes: int,
        max_files: int,
    ) -> None:
        """Write a tree under *dest*. Path-safe; size-capped."""
        ...


@runtime_checkable
class ArtifactVerifier(Protocol):
    """Whether to trust the bytes."""

    name: str

    def verify(self, resolved: Resolved, root: Path) -> None:
        """Raise DigestMismatch (or CatalogError) when the tree is not acceptable."""
        ...
