#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parse an ArtifactLibraryRegistry row into LibraryConfig. Secrets stay SecretRef until ctl reveals them."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from mas.runtime.catalog.errors import NotFound
from mas.runtime.catalog.types import LibraryConfig, RefreshPolicy, Resolved, TrustPolicy


def parse_bytes(text: str | int | None, default: int) -> int:
    if text is None or text == "":
        return default
    if isinstance(text, int):
        return text
    raw = str(text).strip().lower()
    units = {"b": 1, "kb": 1000, "mb": 1_000_000, "gb": 1_000_000_000, "kib": 1024, "mib": 1024**2, "gib": 1024**3}
    for suffix, mul in sorted(units.items(), key=lambda item: -len(item[0])):
        if raw.endswith(suffix):
            return int(float(raw[: -len(suffix)])) * mul
    return int(raw)


def parse_duration(text: str | int | None, default: int) -> int:
    if text is None or text == "":
        return default
    if isinstance(text, int):
        return text
    raw = str(text).strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    for suffix, mul in units.items():
        if raw.endswith(suffix) and raw[: -len(suffix)].replace(".", "", 1).isdigit():
            return int(float(raw[: -len(suffix)]) * mul)
    return int(raw)


def library_from_row(row: Mapping[str, Any], *, headers: Mapping[str, str] | None = None) -> LibraryConfig:
    ident = str(row.get("id") or "").strip()
    protocol = str(row.get("protocol") or "").strip()
    if not ident or not protocol:
        raise ValueError("ArtifactLibraryRegistry entry needs id and protocol")
    kinds_raw = row.get("kinds") or ["skill"]
    kinds = tuple(str(item) for item in kinds_raw if str(item).strip())
    entries_raw = row.get("entries")
    if entries_raw is None:
        entries: tuple[str, ...] = ("*",)
    elif isinstance(entries_raw, str):
        entries = (entries_raw,)
    else:
        entries = tuple(str(item) for item in entries_raw)
    _refresh_raw = row.get("refresh")
    refresh_raw: dict[str, Any] = _refresh_raw if isinstance(_refresh_raw, dict) else {}
    protocol_default_mode = "on-change" if protocol == "mcp" else "ttl"
    _trust_raw = row.get("trust")
    trust_raw: dict[str, Any] = _trust_raw if isinstance(_trust_raw, dict) else {}
    _cache_raw = row.get("cache")
    cache_raw: dict[str, Any] = _cache_raw if isinstance(_cache_raw, dict) else {}
    verify_raw = row.get("verify") or ["digest"]
    verify = tuple(verify_raw) if not isinstance(verify_raw, str) else (verify_raw,)
    header_pairs = tuple((str(k), str(v)) for k, v in (headers or {}).items())
    connection: dict[str, Any] = {}
    for key in ("pipeline", "transport", "timeout", "command", "args", "env", "cwd"):
        if key in row and row[key] not in (None, ""):
            connection[key] = row[key]
    return LibraryConfig(
        id=ident,
        protocol=protocol,
        kinds=kinds or ("skill",),
        url=str(row.get("url") or ""),
        path=str(row.get("path") or ""),
        ref=str(row.get("ref") or "main"),
        api_url=str(row.get("api_url") or ""),
        headers=header_pairs,
        tool_server=str(row.get("tool_server") or ""),
        entries=entries or ("*",),
        discovery=bool(row.get("discovery", True)),
        format=str(row.get("format") or ""),
        codec=str(row.get("codec") or ""),
        verify=verify,
        refresh=RefreshPolicy(
            mode=str(refresh_raw.get("mode") or protocol_default_mode),
            ttl_seconds=parse_duration(refresh_raw.get("ttl"), 3600),
            stale_if_error=bool(refresh_raw.get("stale_if_error", True)),
            cache_ttl_ms=int(refresh_raw["cache_ttl_ms"]) if refresh_raw.get("cache_ttl_ms") is not None else None,
            cache_scope=str(refresh_raw.get("cache_scope") or "public"),
        ),
        trust=TrustPolicy(
            allow_scripts=bool(trust_raw.get("allow_scripts", False)),
            require_digest=bool(trust_raw.get("require_digest", True)),
            max_file_bytes=parse_bytes(trust_raw.get("max_file_bytes"), 1_048_576),
            max_bundle_bytes=parse_bytes(trust_raw.get("max_bundle_bytes"), 16 * 1_048_576),
            max_files=int(trust_raw.get("max_files") or 512),
            allow_unverified=bool(trust_raw.get("allow_unverified", False)),
            allow_sources=tuple(trust_raw.get("allow_sources") or ()),
            allow_publishers=tuple(trust_raw.get("allow_publishers") or ()),
            local=bool(trust_raw.get("local", False)),
        ),
        cache_max_bytes=parse_bytes(cache_raw.get("max_bytes"), 50 * 1_048_576),
        cache_dir=str(cache_raw.get("dir") or ""),
        connection=MappingProxyType(connection),
    )


def enforce_allow_lists(config: LibraryConfig, resolved: Resolved) -> None:
    """Refuse a resolve that is outside an optional host or publisher allow-list."""
    sources = tuple(item.lower() for item in config.trust.allow_sources)
    if sources:
        host = (urlsplit(config.url).hostname or "").lower()
        if host not in sources:
            raise NotFound(f"library {config.id!r} host {host or '(none)'} is not in trust.allow_sources")
    publishers = tuple(item.lower() for item in config.trust.allow_publishers)
    if publishers:
        publisher = (resolved.publisher or "").lower()
        if publisher not in publishers:
            raise NotFound(
                f"library {config.id!r} publisher {resolved.publisher or '(none)'} is not in trust.allow_publishers"
            )
