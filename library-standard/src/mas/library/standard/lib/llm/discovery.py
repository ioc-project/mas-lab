#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model discovery for an LLMProxy leaf whose ``models.allowed`` is ``"*"``.

The leaf asks its endpoint which models it serves, once per process, and keeps the ids. How to ask belongs to the
wire protocol of the leaf: its provider plugin returns a :class:`ModelListing` (a URL, the auth headers, a query and
a parser) from ``model_listing``; the default is the OpenAI-compatible ``GET {api_base}/models``, and a protocol
that cannot list its models raises :class:`ModelListingUnsupported`. A short name an agent writes
(``gpt-4o``) then resolves to the discovered id when no explicit mapping covers it. Discovery is best effort:
a failure logs one warning and the leaf keeps its explicit mappings.

This module does no connection lookup of its own; ``served.discover_wildcard_leaves`` resolves the key and asks the
protocol plugin for the listing, and :func:`ascan_endpoints` asks the endpoints through the provider directory.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
from mas.runtime.contracts.provider_directory import DiscoveryFailed, Listing, Scanner
from mas.runtime.secrets.transport import httpx_client_kwargs_for

if TYPE_CHECKING:
    from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

logger = logging.getLogger(__name__)

WILDCARD = "*"
DEFAULT_DISCOVERY_TIMEOUT = 10.0

# What the endpoints of this process serve: the provider directory, one ``llm`` listing per api_base (without a
# trailing slash), no names after a failed discovery. A run record keeps its ``snapshot_key()``.
_DIRECTORY: StandardProviderDirectory | None = None  # built on first use: it is a plugin, and a start imports none
_VERSION_SUFFIX = re.compile(r"(?:-v\d+(?::\d+)?|@\d{8}|-\d{8})$")


def _directory() -> StandardProviderDirectory:
    global _DIRECTORY
    if _DIRECTORY is None:
        from mas.library.standard.plugins.routing.provider_directory import StandardProviderDirectory

        _DIRECTORY = StandardProviderDirectory(sources=("scan",))
    return _DIRECTORY


def normalize_allowed(raw: Any) -> list[str]:
    """``models.allowed`` as a list: a string is one item, ``"*"`` and ``["*"]`` are the same wildcard.

    ``"*"`` cannot be mixed with model names: the leaf either discovers its models or names them.
    """
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out = [str(item).strip() for item in items if str(item).strip()]
    if WILDCARD in out and len(out) > 1:
        raise ValueError("models.allowed: '*' cannot be mixed with model names; list the names or use '*' alone")
    return out


def is_wildcard_allowed(raw: Any) -> bool:
    """True when the leaf's ``allowed`` is the wildcard (discovery), not an empty or named list."""
    return normalize_allowed(raw) == [WILDCARD]


def discovery_directory() -> StandardProviderDirectory:
    """The provider directory that holds the discovery results of this process."""
    return _directory()


def discovery_snapshot_key() -> str:
    """The hash of what discovery knows: a run record keeps it, so a replay can restore the same listings."""
    return _directory().snapshot_key()


def discovery_state() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """What the endpoints reported, as a cheap token: it differs from an earlier one when a refresh (or a restore)
    changed the models of an endpoint, so a route table built from the earlier one is stale."""
    return tuple((item.provider, item.names) for item in _directory().listings("llm"))


def announce_routing() -> None:
    """Say what discovery now knows to the run (its snapshot and the table version built from it), after a refresh.

    Never fails a run: a state whose listings do not build a table (two endpoints report one model) is not announced,
    and the leaf lookup refuses that name when it is asked."""
    from mas.runtime.contracts.route_table import RouteConflict
    from mas.runtime.registry.llm_provider_registry import route_table_plugin
    from mas.runtime.registry.route_state import RouteState

    state = RouteState(_directory(), route_table_plugin())
    try:
        state.build()
    except RouteConflict:
        return
    state.announce()


def _listing_of(api_base: str) -> Listing | None:
    key = _cache_key(api_base)
    return next((item for item in _directory().listings("llm") if item.provider == key), None)


def _record(api_base: str, ids: Iterable[str], *, error: str = "") -> None:
    _directory().learn(
        Listing(_cache_key(api_base), "llm", tuple(ids), claim="discovered", protocol="llm", ok=not error, error=error)
    )


def discovered_models(api_base: str) -> list[str]:
    """The ids discovered for *api_base* in this process (empty when none were discovered or it failed)."""
    item = _listing_of(api_base)
    return list(item.names) if item is not None else []


def was_discovered(api_base: str) -> bool:
    """Whether *api_base* was already asked (or failed) in this process."""
    return _listing_of(api_base) is not None


def mark_discovery_failed(api_base: str) -> None:
    """Record that *api_base* yields no models, so it is not retried in this process."""
    if _listing_of(api_base) is None:
        _record(api_base, (), error="discovery failed")


def clear_discovered_models() -> None:
    """Forget every discovery result (tests; a long-lived process that changed its endpoints)."""
    _directory().forget()


def _cache_key(api_base: str) -> str:
    return str(api_base or "").strip().rstrip("/")


def parse_model_ids(payload: Any) -> list[str]:
    """Ids from an OpenAI-style list ``{"data": [{"id": ...}, ...]}``; anything else is a ``ValueError``."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("the reply is not an OpenAI model list ({'data': [...]})")
    ids: list[str] = []
    for item in payload["data"]:
        if not isinstance(item, dict) or not str(item.get("id") or "").strip():
            raise ValueError("a model entry has no 'id'")
        ident = str(item["id"]).strip()
        if ident not in ids:
            ids.append(ident)
    return ids


@dataclass(frozen=True)
class ModelListing:
    """One request that lists the models of an endpoint, and how to read its answer."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    key_header: tuple[str, str] | None = None  # (header name, value prefix) the API key travels in
    query: Mapping[str, str] = field(default_factory=dict)
    parse: Callable[[Any], list[str]] = parse_model_ids
    aliases_url: str = ""  # where a gateway says which model stands behind each name it lists (LiteLLM model/info)


class ModelListingUnsupported(Exception):
    """The wire protocol cannot list the models of its endpoint with one keyed HTTP request."""


def run_sync(coro: Any) -> Any:
    """Run *coro* to its end from sync code: in a thread of its own when a loop already runs here."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def _alist_models(listing: ModelListing, key: str, timeout: float) -> list[str]:
    """The ids *listing* reports. Raises ``httpx.HTTPError`` or ``ValueError`` when it cannot."""
    headers = dict(listing.headers)
    if key and listing.key_header:
        headers[listing.key_header[0]] = listing.key_header[1] + key
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, **httpx_client_kwargs_for(listing.url)
    ) as client:
        resp = await client.get(listing.url, headers=headers, params=dict(listing.query))
    if resp.status_code != 200:
        raise ValueError(f"HTTP {resp.status_code}")
    return list(dict.fromkeys(listing.parse(resp.json())))


#: What a host gives to know how to ask one endpoint: the listing request and the revealed key, made at scan time (a
#: key is never held between two scans). It raises when the endpoint cannot be asked at all.
Prepare = Callable[[], tuple["ModelListing", str]]


async def ascan_endpoints(
    endpoints: Mapping[str, Prepare],
    *,
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
    on_aliases: Callable[[dict[str, str]], None] | None = None,
) -> None:
    """Ask each endpoint (by ``api_base``) which models it serves, through the provider directory, once per process.

    Every endpoint is a wildcard claim of the directory with a scanner; one ``refresh`` asks the ones not asked yet,
    each bounded by the directory's timeout. Best effort: an endpoint that cannot be asked logs one warning and is
    recorded with no models, so the leaf keeps its explicit mappings and the endpoint is not asked again in this
    process (``arefresh_discovery`` asks every endpoint again). *on_aliases* gets the real model behind each name a
    gateway serves.
    """
    todo = {_cache_key(base): (base, prepare) for base, prepare in endpoints.items() if not was_discovered(base)}
    if not todo:
        return
    failures: dict[str, BaseException] = {}

    def scanner(base: str, prepare: Prepare) -> Scanner:
        async def scan() -> list[str]:
            try:
                listing, key = prepare()
            except Exception as exc:  # noqa: BLE001 - the host that prepared it says why (it cannot be asked at all)
                failures[_cache_key(base)] = exc
                raise
            try:
                ids = await _alist_models(listing, key, timeout)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("model discovery failed for %s: %s; using the explicit mappings only", listing.url, exc)
                failures[_cache_key(base)] = exc
                raise
            aliases = await _alist_aliases(listing, key, timeout)
            if aliases and on_aliases is not None:
                on_aliases(aliases)
            return ids

        return scan

    _directory().add(
        [Listing(key, "llm", (WILDCARD,), claim="discovered", protocol="llm") for key in todo],
        {key: scanner(base, prepare) for key, (base, prepare) in todo.items()},
    )
    try:
        await _directory().refresh("llm", only=set(todo))
    except DiscoveryFailed:
        pass  # each failed endpoint is recorded below, with its own reason
    for key, (base, _prepare) in todo.items():
        item = _listing_of(base)
        if item is None or WILDCARD in item.names:
            if key not in failures:
                logger.warning("model discovery of %s did not answer in time; using the explicit mappings only", base)
            _record(base, (), error=str(failures.get(key) or "discovery failed"))
    announce_routing()


async def arefresh_discovery() -> None:
    """Ask every endpoint this process has discovered again (a host's timer, a ``refresh`` on demand). An endpoint that
    does not answer keeps the models it last reported. A registry built from the results takes the new models on its
    next call, and the new state is announced to the run."""
    try:
        await _directory().refresh("llm")
    except DiscoveryFailed as exc:
        logger.warning("%s; the models last reported stay", exc)
    announce_routing()


def discovery_due() -> bool:
    """Whether a discovered endpoint is older than the directory's ``ttl_s`` (for a host timer to ask)."""
    return _directory().due()


def discover_models(
    api_base: str,
    listing: ModelListing,
    *,
    key: str = "",
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
) -> list[str]:
    """Ask one endpoint with *listing* once per process (see :func:`ascan_endpoints`); failures warn and return ``[]``.

    *key* is the revealed API key (empty: none); it is sent in ``listing.key_header`` and nowhere else.
    """
    run_sync(ascan_endpoints({api_base: lambda: (listing, key)}, timeout=timeout))
    return discovered_models(api_base)


def parse_gateway_aliases(payload: Any) -> dict[str, str]:
    """``{alias: real model}`` from a LiteLLM ``/model/info`` reply (``model_name`` and ``litellm_params.model``)."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    out: dict[str, str] = {}
    for item in rows if isinstance(rows, list) else []:
        item = item if isinstance(item, dict) else {}
        params = item.get("litellm_params") if isinstance(item.get("litellm_params"), dict) else {}
        alias, real = str(item.get("model_name") or "").strip(), str(params.get("model") or "").strip()
        if alias and real:
            out[alias] = real
    return out


async def _alist_aliases(listing: ModelListing, key: str, timeout: float) -> dict[str, str]:
    """The real model behind each name a LiteLLM-style gateway serves, from the ``aliases_url`` of its listing.

    Best effort and quiet: an endpoint that is not such a gateway (no ``model/info``, another reply) gives ``{}``.
    """
    url = listing.aliases_url
    if not url:
        return {}
    headers = dict(listing.headers)
    if key and listing.key_header:
        headers[listing.key_header[0]] = listing.key_header[1] + key
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, **httpx_client_kwargs_for(url)) as client:
            resp = await client.get(url, headers=headers)
        return parse_gateway_aliases(resp.json()) if resp.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return {}


def discover_gateway_aliases(
    listing: ModelListing, *, key: str = "", timeout: float = DEFAULT_DISCOVERY_TIMEOUT
) -> dict[str, str]:
    """:func:`_alist_aliases` for sync code."""
    return run_sync(_alist_aliases(listing, key, timeout))


def _stem(ident: str) -> str:
    """The last path segment of *ident* without its version decorations (``-20251001``, ``-v1:0``)."""
    last = ident.rsplit("/", 1)[-1]
    previous = None
    while previous != last:
        previous = last
        last = _VERSION_SUFFIX.sub("", last)
    return last


def model_matches(name: str, ident: str) -> bool:
    """Whether the short *name* stands for the discovered id *ident*.

    Two rules. A segment: *name* equals one full ``/``-separated segment (``gpt-4o`` in ``azure/gpt-4o``, not in
    ``azure/gpt-4o-mini``). A stem: *name* is the last segment without its ``-YYYYMMDD`` / ``-vN`` suffixes, or
    ends it after a ``.`` (``claude-haiku-4-5`` in ``bedrock/global.anthropic.claude-haiku-4-5-20251001-v1:0``).
    """
    if not name:
        return False
    if name in ident.split("/"):
        return True
    stem = _stem(ident)
    return stem == name or stem.endswith("." + name)


def resolve_discovered_model(name: str, discovered: Iterable[str]) -> str:
    """The discovered id that *name* means, or *name* unchanged when no discovered id matches.

    An exact discovered id wins. Otherwise :func:`model_matches` picks the candidates: one is the answer, several
    raise ``ValueError`` naming them so the operator adds a mapping.
    """
    ids = list(discovered)
    if not name or not ids or name in ids:
        return name
    matches = [ident for ident in ids if model_matches(name, ident)]
    if not matches:
        return name
    if len(matches) > 1:
        raise ValueError(
            f"model {name!r} matches several discovered models: {', '.join(matches)}; name one or add a mapping"
        )
    return matches[0]
