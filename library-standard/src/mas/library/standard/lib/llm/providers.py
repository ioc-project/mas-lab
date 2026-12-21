#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Build the protocol providers of a session from ``spec.models[]`` and the infra: one plugin per kind and endpoint,
routed by model name, behind the infra pipeline, the model router and (optionally) the response cache."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.library.standard.lib.llm.discovery import discovery_state
from mas.library.standard.lib.llm.served import (
    advertised_models,
    discover_wildcard_leaves,
    infra_model_name,
    leaf_for_model,
    served_rows,
)
from mas.runtime.contracts.model_catalog import current_catalog
from mas.runtime.contracts.tool_semantics import existing_attr
from mas.runtime.registry.llm_provider_registry import (
    LLMProviderRegistry,
    instantiate_llm_provider,
    non_protocol_kinds,
    protocol_kind_from_infra,
)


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
        if kind.lower() in non_protocol_kinds():
            raise ValueError(
                f"spec.models[].kind {kind!r} is not a wire protocol; "
                "a response cache wraps the routed provider and is not claimed here"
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
    from mas.runtime.layers.pipeline import (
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
    # a model an endpoint reports after a refresh joins the table of this registry; the claims are read again then
    registry.watch_claims(
        discovery_state,
        lambda: [
            row.get("models", "*")
            for row in iter_model_provider_specs(manifest, llm_proxy=llm_proxy, llm_proxies=llm_proxies)
        ],
    )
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
    if kind in non_protocol_kinds():
        return inner
    from mas.runtime.layers.compose import response_store_layer
    from mas.runtime.layers.pipeline import wrap_llm_provider_pipeline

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
    from mas.library.standard.lib.llm.model_routing import FailoverProvider, ModelRouting
    from mas.runtime.contracts.model_router import RouteCandidate
    from mas.runtime.registry.llm_model_router import build_router

    declared = {name: leaf["router"] for name, leaf in (leaves or {}).items() if (leaf or {}).get("router")}
    if not declared:
        return provider
    specs = list({repr(sorted(spec.items())): spec for spec in declared.values()}.values())
    if len(specs) > 1:
        raise ValueError(f"LLMProxy leaves {', '.join(sorted(declared))} declare different models.router bindings")
    catalog = current_catalog()
    candidates = [
        RouteCandidate(
            model=row["model"],
            alias=row["alias"] if row["alias"] != row["model"] else "",
            hints=tuple(row["hints"]),
            info=catalog.info(row["model"]),
            leaf=name,
        )
        for name, leaf in (leaves or {}).items()
        for row in served_rows(leaf)
    ]
    if not candidates:
        raise ValueError("models.router has nothing to route between: declare the models under models.served")
    if not isinstance(provider, LLMProviderRegistry):
        only, provider = provider, LLMProviderRegistry()
        provider.register_provider(only, models="*")
    failover = specs[0].get("failover", False)
    routing = ModelRouting(build_router(specs[0]), candidates, failover)
    provider.configure(alternates=routing.alternates, order=routing.order)
    provider.routing = routing  # what an inspection reads: the served models the router picks between
    if not failover:
        return provider
    return FailoverProvider(provider, max_routes=(len(candidates) + 1) * max(1, len(provider.providers())))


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
