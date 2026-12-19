#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""LLM-provider registry — model → protocol-plugin routing, matching tools.

Wire protocols (``openai`` now; ``bedrock`` later) are ``llm_provider`` plugins.
``spec.models[].kind`` claims which protocol owns which model name, the same
way ``spec.providers[].kind`` claims which plugin owns which tool name.

Cache is the ``llm_cache`` layer around the routed provider, not a protocol.
Offline CI replays a recorded live provider through ``llm_cache`` (``raise_on_miss``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from mas.runtime.contracts.tool_semantics import existing_attr
from mas.runtime.layers.lifecycle import Lifecycle
from mas.runtime.registry.llm_model_discovery import (
    ModelListingUnsupported,
    discover_gateway_aliases,
    discover_models,
    discovered_models,
    is_wildcard_allowed,
    mark_discovery_failed,
    normalize_allowed,
    resolve_discovered_model,
    was_discovered,
)
from mas.runtime.registry.llm_provider_protocol import adapt_llm_provider, require_achat_completion
from mas.runtime.secrets.url import origin_text, same_origin

logger = logging.getLogger(__name__)


def _non_protocol_kinds() -> frozenset[str]:
    """Names that wrap a provider and are not a wire protocol: provider rows marked ``wraps_provider``, and the
    layers that store llm responses. A library row declares both; the runtime lists no name."""
    from mas.runtime.layers.compose import layers_declaring
    from mas.runtime.registry import get_registry

    names = {name for name, _ in layers_declaring("stores_llm_responses")}
    for entry in get_registry().entries_of_type("llm_provider"):
        if (entry.attributes or {}).get("wraps_provider"):
            names.update(str(token).lower() for token in entry.shortcuts)
    return frozenset(names)


def leaf_llm_kind(provider: Any) -> str:
    """Walk cache wrappers / routers to the protocol or offline inner kind."""
    seen: set[int] = set()
    current = provider
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = str(existing_attr(current, "kind") or existing_attr(current, "provider_id") or "").strip().lower()
        if kind in _non_protocol_kinds():
            current = existing_attr(current, "inner")
            continue
        if kind:
            return kind
        current = existing_attr(current, "inner")
    return ""


def leaf_api_base(leaf: dict[str, Any] | None) -> str:
    """The ``api_base`` a leaf names (its ``proxy`` block first), or ``""``."""
    raw = dict(leaf or {})
    proxy = raw.get("proxy") if isinstance(raw.get("proxy"), dict) else {}
    return str(proxy.get("api_base") or raw.get("api_base") or raw.get("url") or "").strip()


def default_secret_for(cls: Any, api_base: str) -> Any:
    """The class's ``default_secret`` when the leaf talks to the class's own default endpoint, else ``None``.

    The default secret is the key of the provider's public endpoint (``openai`` for ``api.openai.com``); it is
    never sent to another host. A leaf with no ``api_base`` uses the default endpoint. Any other host needs its
    own ``api_key``: a SecretRef, optional (``{secret: {name: NAME, optional: true}}``) for a server that may
    take none, in which case no auth header is sent while the secret is not set.
    """
    default = getattr(cls, "default_secret", None)
    if default is None:
        return None
    base = str(api_base or "").strip()
    if not base:
        return default
    default_base = str(getattr(cls, "default_api_base", "") or "").strip()
    if default_base and same_origin(base, default_base):
        return default
    return None


def provider_key_ref(api_key: Any, api_base: Any, cls: Any, *, field: str = "api_key") -> Any:
    """The SecretRef a client of provider class *cls* sends to *api_base*: the one default-key policy.

    An explicit *api_key* (a SecretRef) wins. Without one, the class's ``default_secret`` applies only when
    *api_base* is unset or the class's own default endpoint (:func:`default_secret_for`); any other host
    raises ``SecretRefError`` naming that origin (scheme, host, port) and the two ways to fix it. An LLM
    layer, a judge, an embedding or a dataset step that talks the provider's wire calls this.
    """
    from mas.runtime.secrets import SecretRef, SecretRefError
    from mas.runtime.secrets.ref import parse_secret_ref_optional

    ref = parse_secret_ref_optional(api_key, field=field)
    if ref is not None:
        return ref
    base = str(api_base or "").strip()
    default = default_secret_for(cls, base)
    if default is not None:
        return default if isinstance(default, SecretRef) else SecretRef(name=str(default))
    kind = str(getattr(cls, "kind", "") or getattr(cls, "provider_id", "") or getattr(cls, "__name__", "the"))
    remedy = (
        f"Set {field}: {{secret: NAME}} for that server's key, or "
        f"{field}: {{secret: {{name: NAME, optional: true}}}} for a server that takes none."
    )
    if getattr(cls, "default_secret", None) is None:
        raise SecretRefError(f"{field}: the {kind} provider has no default secret. {remedy}")
    raise SecretRefError(
        f"{field}: the call goes to {origin_text(base)}, which is not the default endpoint of the "
        f"{kind} provider, so its default secret is not sent there. {remedy}"
    )


def llm_provider_class(kind: str) -> type:
    """Resolve ``llm_provider`` plugin kind through the plugin URN registry."""
    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("llm_provider", kind)
    if info is None:
        raise KeyError(f"no llm_provider plugin registered for kind {kind!r}")
    return info.load_class()


def default_llm_provider_kind() -> str:
    from mas.runtime.registry import get_registry

    kind = get_registry().default_for("llm_provider")
    if not kind:
        raise ValueError("no llm_provider is the default: name spec.models[].kind, or install a library that sets one")
    return kind


def protocol_kind_from_infra(llm_proxy: dict[str, Any] | None) -> str:
    """Wire-protocol kind from resolved infra (never cache/mock)."""
    proxy = llm_proxy or {}
    kind = str(proxy.get("protocol") or "").strip()
    if kind.lower() in _non_protocol_kinds():
        kind = ""
    if not kind:
        fallback = str(proxy.get("provider") or "").strip()
        if fallback.lower() not in _non_protocol_kinds():
            kind = fallback
    return kind or default_llm_provider_kind()


def llm_provider_kind(llm_proxy: dict[str, Any] | None) -> str:
    """Select the wire-protocol plugin kind (infra ``protocol`` or library default)."""
    return protocol_kind_from_infra(llm_proxy)


def instantiate_llm_provider(
    kind: str,
    spec: dict[str, Any] | None = None,
) -> Any:
    """Instantiate an LLM provider plugin by kind (``from_provider_spec`` first)."""
    cls = llm_provider_class(kind)
    require_achat_completion(cls, name=kind)
    payload = dict(spec or {})
    if payload.get("api_key") is None or payload.get("api_key") == "":
        default = default_secret_for(cls, leaf_api_base(payload))
        if default is not None:
            payload["api_key"] = default
    if payload.get("secret_resolver") is None:
        from mas.runtime.secrets import current_resolver

        payload["secret_resolver"] = current_resolver()
    for name in ("from_provider_spec", "from_infra_spec"):
        factory = getattr(cls, name, None)
        if callable(factory):
            return adapt_llm_provider(factory(payload), name=kind)
    return adapt_llm_provider(cls(), name=kind)


def infra_model_name(model: str, leaf: dict[str, Any] | None) -> str:
    """The model name the endpoint of one LLMProxy leaf is called with.

    Follows ``models.mappings`` aliases on the leaf (cycle is an error). This is a name of the infra (for
    example ``bedrock/global.anthropic.claude-haiku-4-5-...``), not the model's identity: see
    :func:`mas.runtime.engine.llm_model_catalog.canonical_model_id` for that.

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
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    catalog = default_model_catalog()
    for leaf_name, leaf in (leaves or {}).items():
        declared = set()
        for row in served_rows(leaf):
            declared.update((row["model"], row["alias"]))
            if not catalog.add_alias(row["alias"], row["model"], context_window=row.get("context_window")):
                _warn_once(
                    f"served-unknown:{row['model']}",
                    "LLMProxy %r: served model %r is not in the model catalog; its context window, pricing and "
                    "settings are unknown (set models.generation to give them)",
                    leaf_name,
                    row["model"],
                )
        for src, dst in dict((leaf or {}).get("mappings") or {}).items():
            names = (str(src), str(dst or ""))
            if declared.intersection(names) or any(catalog.get(n) is not None for n in names if n):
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
    from mas.runtime.engine.llm_model_catalog import default_model_catalog

    catalog = default_model_catalog()
    for alias, real in aliases.items():
        if catalog.get(alias) is not None:
            continue
        for candidate in (real, real.split("/", 1)[-1]):
            if catalog.add_alias(alias, candidate):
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


def discover_wildcard_leaves(leaves: dict[str, dict[str, Any]] | None) -> None:
    """Ask the endpoint of every leaf with ``models.allowed: "*"`` which models it serves, once per endpoint.

    The key is the leaf's SecretRef resolved like the protocol plugin resolves it, and it travels only where
    :func:`provider_key_ref` allows. Any failure logs one warning and records no models for that endpoint, so
    the run continues with the explicit mappings. A leaf with no ``api_base`` is not discovered.

    It also registers the ``models.served`` aliases with the model catalog (:func:`register_served_models`),
    so every place that sets up the leaves does it once.
    """
    register_served_models(leaves)
    from mas.runtime.secrets import current_resolver
    from mas.runtime.secrets.errors import SecretError
    from mas.runtime.secrets.transport import check_plain_http

    for name, leaf in (leaves or {}).items():
        if not is_wildcard_allowed((leaf or {}).get("allowed")):
            continue
        base = leaf_api_base(leaf)
        if not base:
            logger.warning(
                "LLMProxy %r: models.allowed '*' needs api_base to discover models; using mappings only", name
            )
            continue
        if was_discovered(base):
            continue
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
            listing = listing_for(base, params)
        except (KeyError, ValueError, SecretError, ModelListingUnsupported) as exc:
            logger.warning("LLMProxy %r: model discovery skipped for %s: %s; using mappings only", name, base, exc)
            mark_discovery_failed(base)
            continue
        discover_models(base, listing, key=key)
        register_gateway_aliases(discover_gateway_aliases(listing, key=key))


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


def leaf_for_model(
    model: str,
    leaves: dict[str, dict[str, Any]] | None,
    *,
    default: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pick the LLMProxy leaf that provides *model*, like tool-name routing.

    One leaf: always that leaf (``allowed`` stays informational).
    Several: ``models.allowed`` / mappings are the claim list; an empty
    ``allowed`` is the unique default owner. A named model that no leaf
    claims is an error (``default`` is not used as a silent first-leaf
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
    stars: list[dict[str, Any]] = []
    owners: list[dict[str, Any]] = []
    seen: set[int] = set()
    for leaf in items.values():
        names, is_star = advertised_models(leaf)
        if is_star:
            stars.append(leaf)
            continue
        canon = infra_model_name(key, leaf) if key else ""
        if key and (key in names or canon in names):
            ident = id(leaf)
            if ident not in seen:
                owners.append(leaf)
                seen.add(ident)
    if len(owners) > 1:
        raise ValueError(f"model {key!r} is claimed by more than one LLMProxy")
    if len(owners) == 1:
        return owners[0]
    if len(stars) > 1:
        raise ValueError("two LLMProxy leaves claim all models (empty models.allowed)")
    if len(stars) == 1:
        return stars[0]
    if default is not None and not key:
        return dict(default)
    raise KeyError(f"model {key!r} is not claimed by any of {len(items)} LLMProxy connections")


def apply_llm_endpoint_defaults(
    spec: dict[str, Any],
    llm_proxy: dict[str, Any] | None,
) -> dict[str, Any]:
    """Fill unset connection fields from the matching LLM infra leaf.

    Match is model name → LLMProxy leaf (``models.allowed`` / mappings), then
    ``spec.models[].kind`` → infra ``protocol``. Overlay/spec values win over
    infra, like ``apply_tool_server_defaults``.
    """
    proxy = dict(llm_proxy or {})
    out = dict(spec)
    if not str(out.get("api_base") or "").strip() and proxy.get("api_base"):
        out["api_base"] = proxy["api_base"]
    if out.get("api_key") in (None, "") and proxy.get("api_key") not in (None, ""):
        out["api_key"] = proxy["api_key"]
    if out.get("timeout") is None and proxy.get("timeout") is not None:
        out["timeout"] = proxy["timeout"]
    if "llm_proxy" not in out:
        out["llm_proxy"] = proxy
    if not str(out.get("kind") or "").strip():
        out["kind"] = protocol_kind_from_infra(proxy)
    return out


def iter_model_provider_specs(
    manifest: dict[str, Any] | None,
    *,
    llm_proxy: dict[str, Any] | None = None,
    llm_proxies: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Yield protocol-plugin specs from ``spec.models[]``, matching ``spec.providers[]``.

    Each entry's ``kind`` is the wire protocol. Connection comes from the
    LLMProxy leaf that claims the model name. Entries that share kind+endpoint
    become one plugin. With no ``spec.models``, each leaf claims its
    ``allowed`` list (or ``*``).
    """
    proxy = dict(llm_proxy or {})
    leaves = {str(k).strip(): dict(v) for k, v in (llm_proxies or {}).items() if str(k).strip()}
    if not leaves and proxy:
        leaves = {"default": proxy}
    default_kind = protocol_kind_from_infra(proxy)
    spec_block = (manifest or {}).get("spec") or {}
    models = spec_block.get("models") or []
    if not isinstance(models, list) or not models:
        specs: list[dict[str, Any]] = []
        for leaf in leaves.values() or [proxy]:
            leaf_dict = dict(leaf or proxy)
            kind = protocol_kind_from_infra(leaf_dict)
            claimed, is_star = advertised_models(leaf_dict)
            spec_payload: dict[str, Any] = {
                "kind": kind,
                "models": "*" if is_star else sorted(claimed),
            }
            if leaf_dict.get("pipeline"):
                spec_payload["pipeline"] = list(leaf_dict.get("pipeline") or [])
            specs.append(apply_llm_endpoint_defaults(spec_payload, leaf_dict))
        return specs or [apply_llm_endpoint_defaults({"kind": default_kind, "models": "*"}, proxy)]

    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    routed = [{"model": row["model"]} for leaf in leaves.values() if leaf.get("router") for row in served_rows(leaf)]
    for entry in [*models, *routed]:  # a router may send a call to any served model: its leaf must own them
        if not isinstance(entry, dict):
            continue
        model = str(entry.get("model") or "").strip()
        leaf = leaf_for_model(model, leaves, default=proxy) if leaves else proxy
        leaf_dict = dict(leaf or proxy)
        kind = (
            str(
                entry.get("kind") or entry.get("protocol") or protocol_kind_from_infra(leaf_dict) or default_kind
            ).strip()
            or default_kind
        )
        if kind.lower() in _non_protocol_kinds():
            raise ValueError(
                f"spec.models[].kind {kind!r} is not a wire protocol; "
                "cache wraps the routed provider and is not claimed here"
            )
        conn = (kind, str(leaf_dict.get("api_base") or ""), str(leaf_dict.get("api_key") or ""))
        slot = groups.setdefault(
            conn,
            {
                "kind": kind,
                "leaf": leaf_dict,
                "models": [],
                "reasoning": None,
                "reasoning_effort": None,
                "extra": None,
                "pipeline": list(leaf_dict.get("pipeline") or []),
            },
        )
        if model and model not in slot["models"]:
            slot["models"].append(model)
        canon = infra_model_name(model, leaf_dict) if model else ""
        if canon and canon not in slot["models"]:
            slot["models"].append(canon)
        if slot["reasoning"] is None and entry.get("reasoning") is not None:
            slot["reasoning"] = entry.get("reasoning")
        if slot["reasoning_effort"] is None and entry.get("reasoning_effort"):
            slot["reasoning_effort"] = entry.get("reasoning_effort")
        if slot["extra"] is None and isinstance(entry.get("extra"), dict):
            slot["extra"] = entry.get("extra")

    specs = []
    for slot in groups.values():
        spec_payload: dict[str, Any] = {"kind": slot["kind"], "models": slot["models"] or "*"}
        if slot["reasoning"] is not None:
            spec_payload["reasoning"] = slot["reasoning"]
        if slot["reasoning_effort"]:
            spec_payload["reasoning_effort"] = slot["reasoning_effort"]
        if slot["extra"] is not None:
            spec_payload["extra"] = slot["extra"]
        if slot.get("pipeline"):
            spec_payload["pipeline"] = list(slot.get("pipeline") or [])
        specs.append(apply_llm_endpoint_defaults(spec_payload, slot["leaf"]))
    return specs or [apply_llm_endpoint_defaults({"kind": default_kind, "models": "*"}, proxy)]


class LLMProviderRegistry(Lifecycle):
    """Registry mapping model names to the protocol plugin that owns them.

    Same calling shape as :class:`ToolProviderRegistry`: register plugins, then
    ``achat_completion(model=...)`` is a lookup. ``models: "*"`` is the default
    owner for any name that was not claimed explicitly.
    """

    def __init__(self) -> None:
        self._bindings: list[tuple[Any, str | tuple[str, ...]]] = []
        self._routes: dict[str, Any] | None = None
        self._star: Any | None = None

    def register_provider(
        self,
        provider: Any,
        *,
        models: str | tuple[str, ...] | list[str] = "*",
    ) -> None:
        provider = adapt_llm_provider(provider, name=type(provider).__name__)
        claim: str | tuple[str, ...]
        if models == "*" or models is None:
            claim = "*"
        elif isinstance(models, str):
            claim = (models,)
        else:
            claim = tuple(str(n) for n in models if n)
        self._bindings.append((provider, claim))
        self._routes = None
        self._star = None

    def initialize(self) -> None:
        if self._routes is not None:
            return
        routes: dict[str, Any] = {}
        star: Any | None = None
        for provider, claim in self._bindings:
            if claim == "*":
                if star is not None and star is not provider:
                    raise ValueError("two llm_provider plugins claimed models: '*'")
                star = provider
                continue
            names = claim if isinstance(claim, tuple) else (claim,)
            for name in names:
                existing = routes.get(name)
                if existing is not None and existing is not provider:
                    raise ValueError(
                        f"model {name!r} is claimed by two llm_provider plugins "
                        f"({type(existing).__name__} and {type(provider).__name__})"
                    )
                routes[name] = provider
        self._routes = routes
        self._star = star

    def provider_for(self, model: str) -> Any:
        if self._routes is None:
            self.initialize()
        key = str(model or "").strip()
        if key and key in (self._routes or {}):
            return self._routes[key]
        if self._star is not None:
            return self._star
        if len(self._bindings) == 1:
            return self._bindings[0][0]
        raise KeyError(f"no llm_provider plugin owns model {model!r}")

    def providers(self) -> list[Any]:
        return [binding[0] for binding in self._bindings]

    def stop(self) -> None:
        from mas.runtime.layers.lifecycle import call_stop

        for provider in self.providers():
            call_stop(provider)

    @property
    def kind(self) -> str:
        if self._routes is None:
            self.initialize()
        inner = self._star or (self._bindings[0][0] if self._bindings else None)
        return str(existing_attr(inner, "kind") or existing_attr(inner, "provider_id") or "")

    async def achat_completion(self, *, model: str, **kwargs: Any) -> dict[str, Any]:
        return await self.provider_for(model).achat_completion(model=model, **kwargs)


def llm_providers_from_manifest(
    manifest: dict[str, Any] | None,
    *,
    llm_proxy: dict[str, Any] | None = None,
    llm_proxies: dict[str, dict[str, Any]] | None = None,
    stream: bool = False,
    reasoning_effort: str | None = None,
    reasoning: dict[str, Any] | None = None,
    retry_overlay: dict[str, Any] | None = None,
    media_store: Any = None,
) -> Any:
    """Instantiate protocol plugins from ``spec.models[]`` + infra, like tools.

    One plugin per distinct kind+endpoint. A single plugin is returned
    directly; two or more are wrapped in :class:`LLMProviderRegistry`.
    """
    leaves = {str(k).strip(): dict(v) for k, v in (llm_proxies or {}).items() if str(k).strip()}
    if not leaves and llm_proxy:
        leaves = {"default": dict(llm_proxy)}
    discover_wildcard_leaves(leaves)
    specs = iter_model_provider_specs(manifest, llm_proxy=llm_proxy, llm_proxies=llm_proxies)
    bindings: list[tuple[Any, str | tuple[str, ...] | list[str]]] = []
    from mas.runtime.engine.infra_pipeline import (
        filter_pipeline_for_kind,
        split_pipeline_layers,
        wrap_llm_provider_pipeline,
    )

    for spec in specs:
        kind = str(spec.get("kind") or "").strip()
        if not kind:
            raise ValueError("spec.models entry is missing kind")
        payload = dict(spec)
        payload["stream"] = stream
        if media_store is not None:
            payload["media_store"] = media_store
        if reasoning is not None:
            payload.setdefault("reasoning", reasoning)
        if reasoning_effort:
            payload.setdefault("reasoning_effort", reasoning_effort)
        pipeline = list(payload.pop("pipeline", None) or [])
        if not pipeline:
            pipeline = list((payload.get("llm_proxy") or {}).get("pipeline") or [])
        from mas.runtime.layers.control import resolve_call_pipeline

        pipeline = resolve_call_pipeline(
            manifest.get("spec") if isinstance(manifest, dict) else None,
            pipeline,
            kind="llm",
            retry_overlay=retry_overlay if isinstance(retry_overlay, dict) else None,
        )
        from mas.runtime.layers.compose import merge_protocol_layers

        pipeline = merge_protocol_layers(pipeline, plugin_type="llm_provider", kind=kind, spec=payload)
        _, per_leaf = split_pipeline_layers(pipeline)
        provider = wrap_llm_provider_pipeline(
            instantiate_llm_provider(kind, payload),
            filter_pipeline_for_kind(per_leaf, "llm"),
        )
        bindings.append((provider, spec.get("models", "*")))
    if not bindings:
        raise ValueError("no llm_provider plugin could be instantiated")
    if len(bindings) == 1:
        return bindings[0][0]
    registry = LLMProviderRegistry()
    for provider, models in bindings:
        registry.register_provider(provider, models=models)
    registry.initialize()
    return registry


def wrap_llm_provider_cache(
    inner: Any,
    *,
    cache_path: Path | None = None,
    cache_read: bool = True,
    cache_write: bool = True,
    cache_raise_on_miss: bool = False,
) -> Any:
    """The engine ``llm_cache`` layer in front of a routed protocol plugin."""
    if inner is None:
        return inner
    kind = str(existing_attr(inner, "kind") or existing_attr(inner, "provider_id") or "").strip().lower()
    if kind in _non_protocol_kinds():
        return inner
    from mas.runtime.engine.infra_pipeline import wrap_llm_provider_pipeline
    from mas.runtime.layers.compose import response_store_layer

    params: dict[str, Any] = {
        "allow_read": cache_read,
        "allow_write": cache_write,
        "raise_on_miss": cache_raise_on_miss,
    }
    if cache_path is not None:
        params["cache_path"] = str(cache_path)
    return wrap_llm_provider_pipeline(
        inner,
        [{"layer": response_store_layer(), "for": ["llm"], "params": params}],
    )


def routed_provider(provider: Any, leaves: dict[str, dict[str, Any]] | None) -> Any:
    """*provider* behind the ``models.router`` an infra leaf declares, routing among the served models of all leaves.

    One router only: leaves that declare it must agree. A router with no ``models.served`` row has nothing to
    choose between, which is an error.
    """
    from mas.runtime.contracts.model_router import RouteCandidate
    from mas.runtime.engine.llm_model_catalog import default_model_catalog
    from mas.runtime.registry.llm_model_router import RoutedProvider, build_router

    declared = {name: leaf["router"] for name, leaf in (leaves or {}).items() if (leaf or {}).get("router")}
    if not declared:
        return provider
    specs = list({repr(sorted(spec.items())): spec for spec in declared.values()}.values())
    if len(specs) > 1:
        raise ValueError(f"LLMProxy leaves {', '.join(sorted(declared))} declare different models.router bindings")
    catalog = default_model_catalog()
    candidates = [
        RouteCandidate(
            model=row["model"],
            alias=row["alias"] if row["alias"] != row["model"] else "",
            hints=tuple(row["hints"]),
            info=catalog.get(row["model"]),
            leaf=name,
        )
        for name, leaf in (leaves or {}).items()
        for row in served_rows(leaf)
    ]
    if not candidates:
        raise ValueError("models.router has nothing to route between: declare the models under models.served")
    return RoutedProvider(provider, build_router(specs[0]), candidates)


def llm_provider_from_infra(
    llm_proxy: dict[str, Any] | None,
    *,
    llm_proxies: dict[str, dict[str, Any]] | None = None,
    stream: bool = False,
    reasoning_effort: str | None = None,
    reasoning: dict[str, Any] | None = None,
    cache_path: Path | None = None,
    wrap_cache: bool = False,
    cache_read: bool = True,
    cache_write: bool = True,
    cache_raise_on_miss: bool = False,
    manifest: dict[str, Any] | None = None,
    retry_overlay: dict[str, Any] | None = None,
    media_store: Any = None,
) -> Any:
    """Build the routed protocol provider, optionally wrapping it with cache."""
    inner = llm_providers_from_manifest(
        manifest,
        llm_proxy=llm_proxy,
        llm_proxies=llm_proxies,
        stream=stream,
        reasoning_effort=reasoning_effort,
        reasoning=reasoning,
        retry_overlay=retry_overlay,
        media_store=media_store,
    )
    inner = routed_provider(inner, llm_proxies or ({"default": llm_proxy} if llm_proxy else None))
    if not wrap_cache:
        return inner
    return wrap_llm_provider_cache(
        inner,
        cache_path=cache_path,
        cache_read=cache_read,
        cache_write=cache_write,
        cache_raise_on_miss=cache_raise_on_miss,
    )
