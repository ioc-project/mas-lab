#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model discovery for an LLMProxy leaf whose ``models.allowed`` is ``"*"``.

The leaf asks its endpoint which models it serves, once per process, and keeps the ids. How to ask belongs to the
wire protocol of the leaf: its provider plugin returns a :class:`ModelListing` (a URL, the auth headers, a query and
a parser) from ``model_listing``; the default is the OpenAI-compatible ``GET {api_base}/models``, and a protocol
that cannot list its models raises :class:`ModelListingUnsupported`. A short name an agent writes
(``gpt-4o``) then resolves to the discovered id when no explicit mapping covers it. Discovery is best effort:
a failure logs one warning and the leaf keeps its explicit mappings.

This module does no connection lookup of its own; the registry (``discover_wildcard_leaves``) resolves the key,
asks the protocol plugin for the listing and calls :func:`discover_models` with it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from mas.runtime.secrets.transport import httpx_client_kwargs_for

logger = logging.getLogger(__name__)

WILDCARD = "*"
DEFAULT_DISCOVERY_TIMEOUT = 10.0

# Process cache: api_base (without a trailing slash) -> discovered ids, empty after a failed discovery.
_DISCOVERED: dict[str, tuple[str, ...]] = {}
_VERSION_SUFFIX = re.compile(r"(?:-v\d+(?::\d+)?|@\d{8}|-\d{8})$")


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


def discovered_models(api_base: str) -> list[str]:
    """The ids discovered for *api_base* in this process (empty when none were discovered or it failed)."""
    return list(_DISCOVERED.get(_cache_key(api_base), ()))


def was_discovered(api_base: str) -> bool:
    """Whether *api_base* was already asked (or failed) in this process."""
    return _cache_key(api_base) in _DISCOVERED


def mark_discovery_failed(api_base: str) -> None:
    """Record that *api_base* yields no models, so it is not retried in this process."""
    _DISCOVERED.setdefault(_cache_key(api_base), ())


def clear_discovered_models() -> None:
    """Forget every discovery result (tests; a long-lived process that changed its endpoints)."""
    _DISCOVERED.clear()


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


def discover_models(
    api_base: str,
    listing: ModelListing,
    *,
    key: str = "",
    timeout: float = DEFAULT_DISCOVERY_TIMEOUT,
) -> list[str]:
    """Run *listing* once per process for *api_base*; failures warn and return ``[]``.

    *key* is the revealed API key (empty: none); it is sent in ``listing.key_header`` and nowhere else.

    The result, failed or not, is cached: a second call for the same endpoint does not hit it again.
    """
    cache_key = _cache_key(api_base)
    if cache_key in _DISCOVERED:
        return list(_DISCOVERED[cache_key])
    ids: tuple[str, ...] = ()
    try:
        headers = dict(listing.headers)
        if key and listing.key_header:
            headers[listing.key_header[0]] = listing.key_header[1] + key
        with httpx.Client(timeout=timeout, follow_redirects=False, **httpx_client_kwargs_for(listing.url)) as client:
            resp = client.get(listing.url, headers=headers, params=dict(listing.query))
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        ids = tuple(dict.fromkeys(listing.parse(resp.json())))
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("model discovery failed for %s: %s; using the explicit mappings only", listing.url, exc)
        ids = ()
    _DISCOVERED[cache_key] = ids
    return list(ids)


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


def discover_gateway_aliases(
    listing: ModelListing, *, key: str = "", timeout: float = DEFAULT_DISCOVERY_TIMEOUT
) -> dict[str, str]:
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
        with httpx.Client(timeout=timeout, follow_redirects=False, **httpx_client_kwargs_for(url)) as client:
            resp = client.get(url, headers=headers)
        return parse_gateway_aliases(resp.json()) if resp.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return {}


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
