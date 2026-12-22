#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The models an infra serves: which leaf owns a model, the names it is served by (``models.served``, mappings,
gateway aliases), and what its endpoint says it serves (discovery)."""

from __future__ import annotations

import logging
from typing import Any

from mas.library.standard.lib.llm.discovery import (
    ModelListing,
    ModelListingUnsupported,
    Prepare,
    ascan_endpoints,
    discovered_models,
    is_wildcard_allowed,
    normalize_allowed,
    resolve_discovered_model,
    run_sync,
    was_discovered,
)
from mas.library.standard.plugins.routing.route_table import StandardRouteTable
from mas.runtime.contracts.model_catalog import current_catalog
from mas.runtime.contracts.provider_directory import Listing
from mas.runtime.contracts.route_table import WILDCARD, RouteConflict
from mas.runtime.registry.llm_provider_registry import (
    leaf_api_base,
    llm_provider_class,
    protocol_kind_from_infra,
    provider_key_ref,
)

logger = logging.getLogger(__name__)


def infra_model_name(model: str, leaf: dict[str, Any] | None) -> str:
    """The model name the endpoint of one LLMProxy leaf is called with.

    Follows ``models.mappings`` aliases on the leaf (cycle is an error). This is a name of the infra (for
    example ``bedrock/global.anthropic.claude-haiku-4-5-...``), not the model's identity: see
    :meth:`mas.runtime.contracts.model_catalog.ModelCatalogContract.canonical` for that.

    A leaf with ``models.allowed: "*"`` then resolves a name no mapping covers to the model its endpoint
    discovered (:func:`resolve_discovered_model`); a discovered id, or a name no id matches, is returned as is.
    """
    mappings = dict((leaf or {}).get("mappings") or {})
    current = str(model or "").strip()
    seen: set[str] = set()
    while current and current in mappings:
        if current in seen:
            raise ValueError(f"infra model mapping cycle involving {model!r}")
        seen.add(current)
        nxt = str(mappings[current] or "").strip()
        if not nxt or nxt == current:
            break
        current = nxt
    if is_wildcard_allowed((leaf or {}).get("allowed")):
        return resolve_discovered_model(current, discovered_models(leaf_api_base(leaf)))
    return current


def parse_served(raw: Any, *, where: str = "models.served") -> list[dict[str, Any]]:
    """The `models.served` rows of one leaf, checked: `{model, alias, hints[, context_window]}`, alias filled in."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{where}: expected a list of {{model, alias, hints}} rows")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not str(item.get("model") or "").strip():
            raise ValueError(f"{where}[{i}]: a row needs `model`, the real model name")
        model = str(item["model"]).strip()
        alias = str(item.get("alias") or model).strip()
        hints = item.get("hints") or []
        hints = [hints] if isinstance(hints, str) else hints
        if model in seen:
            raise ValueError(f"{where}: model {model!r} is declared twice")
        seen.add(model)
        row: dict[str, Any] = {
            "model": model,
            "alias": alias,
            "hints": [str(h).strip() for h in hints if str(h).strip()],
        }
        if item.get("context_window") is not None:
            try:
                window = int(item["context_window"])
            except (TypeError, ValueError):
                window = 0
            if window < 1:
                raise ValueError(f"{where}[{i}]: context_window must be an integer >= 1")
            row["context_window"] = window
        rows.append(row)
    return rows


def served_rows(leaf: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [row for row in ((leaf or {}).get("served") or []) if isinstance(row, dict)]


def register_served_models(leaves: dict[str, dict[str, Any]] | None) -> None:
    """Teach the model catalog the aliases the infra serves models by, and say what stays unknown.

    ``alias`` of a ``models.served`` row resolves to the catalog entry of its real ``model``, so the context
    window, pricing and settings of the real model apply to a call made by the alias. A mapping whose target
    the catalog does not know, and no row covers, gets one warning: the model behind it is not declared.
    """
    catalog = current_catalog()
    for leaf_name, leaf in (leaves or {}).items():
        declared = set()
        for row in served_rows(leaf):
            declared.update((row["model"], row["alias"]))
            if not catalog.alias(row["alias"], row["model"], context_window=row.get("context_window")):
                _warn_once(
                    f"served-unknown:{row['model']}",
                    "LLMProxy %r: served model %r is not in the model catalog; its context window, pricing and "
                    "settings are unknown (set models.generation to give them)",
                    leaf_name,
                    row["model"],
                )
        for src, dst in dict((leaf or {}).get("mappings") or {}).items():
            names = (str(src), str(dst or ""))
            if declared.intersection(names) or any(catalog.info(n) is not None for n in names if n):
                continue
            _warn_once(
                f"mapping-unknown:{src}",
                "LLMProxy %r: the real model behind %r is not declared. Add a models.served row "
                "({model: <real model>, alias: %s}) so the catalog data of the real model applies",
                leaf_name,
                str(src),
                str(dst or src),
            )


def register_gateway_aliases(aliases: dict[str, str]) -> None:
    """Make each name a gateway reports resolve to the catalog entry of the model behind it.

    The real model is a gateway's own spelling (``hosted_vllm/google/gemma-4-26B-A4B-it``): the catalog is asked
    for it, then for it without its first segment, the provider. A name the catalog already knows, or whose
    model it does not know, is left as it is (``mas-ctl validate`` and the first call say so).
    """
    catalog = current_catalog()
    for alias, real in aliases.items():
        if catalog.info(alias) is not None:
            continue
        for candidate in (real, real.split("/", 1)[-1]):
            if catalog.alias(alias, candidate):
                break


_WARNED: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        logger.warning(message, *args)


def model_for_hint(hint: str, leaves: dict[str, dict[str, Any]] | None) -> str | None:
    """The real model of the ``models.served`` row a hint picks, across the leaves; None when no row is declared.

    A row matches when its ``hints`` hold the hint (case-insensitive), else when its real model name contains
    it. Rows that match on hints win over rows that match on the name. Several rows at the same level are an
    error that lists them; no match is an error that lists the hints on offer.
    """
    wanted = str(hint or "").strip().lower()
    rows = [row for leaf in (leaves or {}).values() for row in served_rows(leaf)]
    if not wanted or not rows:
        return None
    for level in (
        [r for r in rows if wanted in (h.lower() for h in r["hints"])],
        [r for r in rows if wanted in r["model"].lower()],
    ):
        models = sorted({r["model"] for r in level})
        if len(models) == 1:
            return models[0]
        if models:
            raise ValueError(
                f"model hint {hint!r} matches several served models: {', '.join(models)}. Be more specific"
            )
    offered = sorted({h for r in rows for h in r["hints"]} | {r["model"] for r in rows})
    raise ValueError(f"model hint {hint!r} matches no served model. Hints and models on offer: {', '.join(offered)}")


def _prepare(name: str, leaf: dict[str, Any], base: str) -> Prepare:
    """How to ask the endpoint of one leaf: its protocol's listing request and the API key, made at scan time.

    The key is the leaf's SecretRef resolved like the protocol plugin resolves it, and it travels only where
    :func:`provider_key_ref` allows."""
    from mas.runtime.secrets import current_resolver
    from mas.runtime.secrets.errors import SecretError
    from mas.runtime.secrets.transport import check_plain_http

    def prepare() -> tuple[ModelListing, str]:
        try:
            cls = llm_provider_class(protocol_kind_from_infra(leaf))
            try:
                listing_for = cls.model_listing
            except AttributeError:
                raise ModelListingUnsupported(f"the {cls.__name__} provider has no model listing") from None
            ref = provider_key_ref(leaf.get("api_key"), base, cls)
            key = current_resolver().reveal_or_none(ref) or ""
            if key:
                check_plain_http(base, what="API key")
            params = {**leaf, **(leaf.get("proxy") if isinstance(leaf.get("proxy"), dict) else {})}
            return listing_for(base, params), key
        except (KeyError, ValueError, SecretError, ModelListingUnsupported) as exc:
            logger.warning("LLMProxy %r: model discovery skipped for %s: %s; using mappings only", name, base, exc)
            raise

    return prepare


def _wildcard_endpoints(leaves: dict[str, dict[str, Any]] | None) -> dict[str, Prepare]:
    """The endpoints to ask: every leaf with ``models.allowed: "*"`` and an ``api_base``, once per endpoint."""
    register_served_models(leaves)
    endpoints: dict[str, Prepare] = {}
    for name, leaf in (leaves or {}).items():
        if not is_wildcard_allowed((leaf or {}).get("allowed")):
            continue
        base = leaf_api_base(leaf)
        if not base:
            logger.warning(
                "LLMProxy %r: models.allowed '*' needs api_base to discover models; using mappings only", name
            )
            continue
        if not was_discovered(base):
            endpoints.setdefault(base, _prepare(name, leaf, base))
    return endpoints


async def adiscover_wildcard_leaves(leaves: dict[str, dict[str, Any]] | None) -> None:
    """Ask the endpoint of every leaf with ``models.allowed: "*"`` which models it serves, once per endpoint, through
    the provider directory (:func:`ascan_endpoints`).

    Any failure logs one warning and records no models for that endpoint, so the run continues with the explicit
    mappings. A leaf with no ``api_base`` is not discovered. It also registers the ``models.served`` aliases with the
    model catalog (:func:`register_served_models`), so every place that sets up the leaves does it once.
    """
    await ascan_endpoints(_wildcard_endpoints(leaves), on_aliases=register_gateway_aliases)


def discover_wildcard_leaves(leaves: dict[str, dict[str, Any]] | None) -> None:
    """:func:`adiscover_wildcard_leaves` for the sync set-up of a session."""
    endpoints = _wildcard_endpoints(leaves)
    if endpoints:
        run_sync(ascan_endpoints(endpoints, on_aliases=register_gateway_aliases))


def advertised_models(leaf: dict[str, Any] | None) -> tuple[set[str], bool]:
    """Names this LLMProxy leaf claims, plus whether it is the default (``*``) owner.

    A leaf with no ``allowed`` list is the star, like a local tool provider. ``allowed: "*"`` claims the
    models its endpoint discovered (none when discovery failed) plus its mapping keys; it is not the star.
    """
    allowed = normalize_allowed((leaf or {}).get("allowed"))
    if not allowed:
        return set(), True
    names = set(discovered_models(leaf_api_base(leaf))) if is_wildcard_allowed(allowed) else set(allowed)
    for row in served_rows(leaf):
        names.update((row["model"], row["alias"]))
    mappings = dict((leaf or {}).get("mappings") or {})
    for src, dst in mappings.items():
        token = str(src).strip()
        if token:
            names.add(token)
        dest = str(dst or "").strip()
        if dest:
            names.add(infra_model_name(dest, leaf))
    return names, False


def _leaf_listings(items: dict[str, dict[str, Any]], key: str) -> list[Listing]:
    """What each LLMProxy leaf claims of the name *key*, as listings of the route table: a name the leaf lists or maps
    is explicit, one its endpoint discovered is discovered, and a leaf with no ``allowed`` list is the local default
    (``*``) of any other name. Only *key* is listed: a tie over another name is no business of this call."""
    listings: list[Listing] = []
    for name, leaf in items.items():
        names, is_star = advertised_models(leaf)
        if is_star:
            listings.append(Listing(name, "llm", (WILDCARD,), claim="local", protocol="llm_proxy"))
            continue
        found = set(discovered_models(leaf_api_base(leaf))) if is_wildcard_allowed(leaf.get("allowed")) else set()
        explicit = names - found
        if key and infra_model_name(key, leaf) in names:  # the name an endpoint is called with also claims it
            explicit.add(key)
        if key in explicit:
            listings.append(Listing(name, "llm", (key,), claim="explicit", protocol="llm_proxy"))
        elif key in found:
            listings.append(Listing(name, "llm", (key,), claim="discovered", protocol="llm_proxy"))
    return listings


def leaf_for_model(
    model: str,
    leaves: dict[str, dict[str, Any]] | None,
    *,
    default: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pick the LLMProxy leaf that provides *model*: the best route of the standard route table.

    One leaf: always that leaf (``allowed`` stays informational).
    Several: ``models.allowed`` / mappings / served rows are explicit claims, discovered ids come next, and a leaf
    with an empty ``allowed`` is the default owner of any other name. Two leaves at the same level for one name
    is an error. A named model that no leaf claims is an error (``default`` is not used as a silent first-leaf
    fallback). Pin-to-infra is a later change.
    """
    items = {str(k).strip(): dict(v) for k, v in (leaves or {}).items() if str(k).strip()}
    if not items:
        if default is not None:
            return dict(default)
        raise KeyError(f"no LLMProxy leaf owns model {model!r}")
    if len(items) == 1:
        return next(iter(items.values()))

    key = str(model or "").strip()
    listings = _leaf_listings(items, key)
    table = StandardRouteTable()
    try:
        owners = table.build(item for item in listings if item.claim != "local")
    except RouteConflict as exc:
        raise ValueError(f"model {exc.name!r} is claimed by more than one LLMProxy") from exc
    routes = owners.resolve("llm", key)
    if not routes:  # only a name no leaf claims goes to the default owner
        try:
            routes = table.build(item for item in listings if item.claim == "local").resolve("llm", key)
        except RouteConflict as exc:
            raise ValueError("two LLMProxy leaves claim all models (empty models.allowed)") from exc
    if routes:
        return items[routes[0].provider]
    if default is not None and not key:
        return dict(default)
    raise KeyError(f"model {key!r} is not claimed by any of {len(items)} LLMProxy connections")
