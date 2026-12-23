#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kind-agnostic catalog values. The runtime carries them; plugins set them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from mas.runtime.catalog.selector import Selector


class TrustLevel(StrEnum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    NONE = "none"


@dataclass(frozen=True)
class Trust:
    """Attestation the source claims. The runtime does not interpret it."""

    level: TrustLevel = TrustLevel.NONE
    evidence: str = "none"


@dataclass(frozen=True)
class FileEntry:
    path: str
    size: int
    digest: str
    executable: bool = False


@dataclass(frozen=True)
class EntryInfo:
    name: str
    kind: str
    versions: tuple[str, ...] = ()
    latest: str = ""
    description: str = ""
    digest: str | None = None
    trust: Trust = field(default_factory=Trust)
    uri: str | None = None
    publisher: str = ""


@dataclass(frozen=True)
class ListPage:
    entries: tuple[EntryInfo, ...] = ()
    next_cursor: str | None = None


@dataclass(frozen=True)
class Resolved:
    name: str
    kind: str
    version: str
    digest: str
    files: tuple[FileEntry, ...] = ()
    etag: str | None = None
    source_id: str = ""
    selector: str = ""
    uri: str | None = None
    publisher: str = ""
    trust: Trust = field(default_factory=Trust)


@dataclass(frozen=True)
class ArtifactRef:
    """A parsed ``[@source/]name[@selector]`` string."""

    name: str
    source: str = ""
    selector: Selector = field(default_factory=Selector.latest)
    raw: str = ""


@dataclass(frozen=True)
class RefreshPolicy:
    mode: str = "ttl"  # always | ttl | never | on-change
    ttl_seconds: int = 3600
    stale_if_error: bool = True
    cache_ttl_ms: int | None = None
    cache_scope: str = "public"  # public | private


@dataclass(frozen=True)
class TrustPolicy:
    allow_scripts: bool = False
    require_digest: bool = True
    max_file_bytes: int = 1_048_576
    max_bundle_bytes: int = 16 * 1_048_576
    max_files: int = 512
    allow_unverified: bool = False
    allow_sources: tuple[str, ...] = ()
    allow_publishers: tuple[str, ...] = ()
    local: bool = False


@dataclass(frozen=True)
class LibraryConfig:
    """One ArtifactLibraryRegistry row, secrets already revealed into headers."""

    id: str
    protocol: str
    kinds: tuple[str, ...] = ("skill",)
    url: str = ""
    path: str = ""
    ref: str = "main"
    api_url: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    tool_server: str = ""
    entries: tuple[str, ...] = ("*",)
    discovery: bool = True
    format: str = ""
    codec: str = ""
    verify: tuple[str, ...] = ("digest",)
    refresh: RefreshPolicy = field(default_factory=RefreshPolicy)
    trust: TrustPolicy = field(default_factory=TrustPolicy)
    cache_max_bytes: int = 50 * 1_048_576
    cache_dir: str = ""
    connection: Mapping[str, Any] = field(default_factory=dict)
