#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Simplified infra/v1 models for v2 ctl (aligned with mas-lab InfraManifest)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mas.library.standard.lib.llm.discovery import normalize_allowed
from mas.runtime.secrets import SecretRef
from mas.runtime.secrets.ref import parse_secret_ref_optional


def _providers_from_document(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, leaf in raw.items():
        token = str(name).strip()
        if token and isinstance(leaf, dict):
            out[token] = dict(leaf)
    return out


def _pipeline_from_spec(spec: dict[str, Any]) -> list[dict[str, Any]]:
    from mas.runtime.layers.compose import stamp_layer_step

    raw = spec.get("pipeline")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(stamp_layer_step(item))
    return out


def _protocol_proxy_fields() -> frozenset[str]:
    """The ``proxy`` fields installed protocol layers declare (``proxy_fields`` on their library row).

    ctl names no protocol and no vendor field: a row says which extra ``proxy`` fields its POST needs.
    retry and other wrap fields are not on any row (they belong on the pipeline, not the POST).
    """
    from mas.runtime.registry import get_registry

    names: set[str] = set()
    for entry in get_registry().entries_of_type("layer"):
        declared = (entry.attributes or {}).get("proxy_fields")
        if isinstance(declared, (list, tuple)):
            names.update(str(name) for name in declared)
    return frozenset(names)


def proxy_protocol_fields(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw or {}
    return {key: src[key] for key in _protocol_proxy_fields() if key in src}


def _manifest_form(node: Any) -> Any:
    """*node* with every SecretRef as its manifest mapping (``{secret: ...}``), the form a schema accepts."""
    if isinstance(node, SecretRef):
        return node.to_manifest()
    if isinstance(node, dict):
        return {key: _manifest_form(value) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_manifest_form(item) for item in node]
    return node


@dataclass
class ProxySpec:
    api_base: str = ""
    api_key: SecretRef | None = None
    timeout: float | None = None
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelDefaults:
    llm: str | None = None
    embed: str | None = None


@dataclass
class ModelsSpec:
    allowed: list[str] = field(default_factory=list)
    default_llm: str | None = None
    default_embed: str | None = None
    mappings: dict[str, str] = field(default_factory=dict)
    served: list[dict[str, Any]] = field(default_factory=list)
    router: dict[str, Any] = field(default_factory=dict)
    generation: dict[str, Any] = field(default_factory=dict)

    @property
    def defaults(self) -> ModelDefaults:
        return ModelDefaults(llm=self.default_llm, embed=self.default_embed)

    def resolve(self, model: str) -> str:
        return self.mappings.get(model, model)


def _models_spec(models_raw: dict[str, Any], defaults: dict[str, Any], *, where: str) -> ModelsSpec:
    """The ``models`` block: ``served`` rows checked, each giving ``mappings`` its ``model: alias`` line."""
    from mas.library.standard.lib.llm.served import parse_served

    served = parse_served(models_raw.get("served"), where=f"{where}: models.served")
    mappings = dict(models_raw.get("mappings") or {})
    for row in served:
        if row["alias"] == row["model"]:
            continue
        if mappings.get(row["model"], row["alias"]) != row["alias"]:
            raise ValueError(
                f"{where}: {row['model']!r} is in models.served (alias {row['alias']!r}) and in models.mappings "
                f"({mappings[row['model']]!r}): keep one"
            )
        mappings[row["model"]] = row["alias"]
    router = models_raw.get("router") or {}
    if not isinstance(router, dict) or (router and not str(router.get("type") or "").strip()):
        raise ValueError(f"{where}: models.router is {{type: <model_router plugin>, params: {{...}}}}")
    return ModelsSpec(
        allowed=normalize_allowed(models_raw.get("allowed") or models_raw.get("available") or []),
        default_llm=defaults.get("llm"),
        default_embed=defaults.get("embed") or defaults.get("embedding"),
        mappings=mappings,
        served=served,
        router=dict(router),
        generation=dict(models_raw.get("generation") or {}),
    )


def _stores_from_spec(raw: Any, *, where: str) -> dict[str, dict[str, Any]]:
    """``spec.stores`` of a ``Datastore`` row: a password is a SecretRef, a uri or endpoint holds no credentials."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: stores is a mapping of store name to row")
    from mas.runtime.secrets.url import check_url_has_no_credentials

    stores: dict[str, dict[str, Any]] = {}
    for name, row in raw.items():
        if not isinstance(row, dict):
            raise ValueError(f"{where}: store {name!r} is a mapping")
        out = dict(row)
        label = f"{where}: store {name!r}"
        if out.get("password") is not None:
            out["password"] = parse_secret_ref_optional(out["password"], field=f"{label} password")
        for key in ("uri", "endpoint"):
            if out.get(key) is not None:
                check_url_has_no_credentials(str(out[key]), field=f"{label} {key}")
        port = out.get("port")
        if port is not None and (isinstance(port, bool) or not isinstance(port, int)):
            raise ValueError(f"{label}: port must be an integer, got {port!r}")
        stores[str(name)] = out
    return stores


@dataclass
class InfraManifest:
    name: str = ""
    kind: str = ""
    proxy: ProxySpec = field(default_factory=ProxySpec)
    models: ModelsSpec = field(default_factory=ModelsSpec)
    model_access: dict[str, Any] = field(default_factory=dict)
    protocol: str = ""
    pipeline: list[dict[str, Any]] = field(default_factory=list)
    runtime_engine: dict[str, Any] = field(default_factory=dict)
    tool_servers: list[dict[str, Any]] = field(default_factory=list)
    artifact_libraries: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    applications: dict[str, dict[str, Any]] = field(default_factory=dict)
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    stacks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    identities: dict[str, dict[str, Any]] = field(default_factory=dict)
    sandboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    memories: dict[str, dict[str, Any]] = field(default_factory=dict)
    authorizations: dict[str, dict[str, Any]] = field(default_factory=dict)
    hooks: dict[str, dict[str, Any]] = field(default_factory=dict)
    # ``Datastore`` rows: store name -> row (``neo4j``, ``clickhouse``, ``otel``, any name); a password is a SecretRef.
    stores: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> InfraManifest:
        from mas.runtime.secrets import prepare_manifest
        from mas.runtime.spec.source import load_yaml_file

        p = Path(path).resolve()
        data = load_yaml_file(p)
        if not isinstance(data, dict):
            raise ValueError(f"{p}: expected mapping")
        return cls.from_document(prepare_manifest(data))

    @classmethod
    def from_document(cls, data: dict[str, Any]) -> InfraManifest:
        """Rebuild an effective infra model from a schema-shaped document."""
        meta = data.get("metadata") or {}
        spec = data.get("spec") or {}
        kind = data.get("kind", "")
        applications: dict[str, dict[str, Any]] = {}
        raw_endpoints = spec.get("endpoints") or {}
        if isinstance(raw_endpoints, dict):
            applications = {
                str(name): dict(endpoint) if isinstance(endpoint, dict) else {"url": str(endpoint)}
                for name, endpoint in raw_endpoints.items()
            }
        proxy_raw = spec.get("proxy") or spec.get("server") or {}
        models_raw = spec.get("models") or {}
        defaults = models_raw.get("defaults") or spec.get("defaults") or {}
        api_key = parse_secret_ref_optional(proxy_raw.get("api_key"), field="api_key")
        name = str(meta.get("name", ""))
        pipeline = _pipeline_from_spec(spec)
        stacks: dict[str, list[dict[str, Any]]] = {}
        if str(kind) == "Stack":
            raw_layers = spec.get("layers") if spec.get("layers") is not None else spec.get("pipeline")
            from mas.runtime.layers.compose import stamp_layer_step

            pipeline = [stamp_layer_step(item) for item in (raw_layers or []) if isinstance(item, dict)]
            stacks = {name or "stack": list(pipeline)}
        sandboxes: dict[str, dict[str, Any]] = {}
        if str(kind) == "Sandbox":
            from mas.runtime.contracts.sandbox import parse_sandbox_row

            sandboxes = {name or "sandbox": parse_sandbox_row(spec, where=f"Sandbox {name or 'sandbox'}")}
        memories: dict[str, dict[str, Any]] = {}
        if str(kind) == "Memory":
            from mas.ctl.infra.memory_rows import parse_memory_row

            memories = {name or "memory": parse_memory_row(spec, f"Memory {name or 'memory'}")}
        identities = {
            str(row["id"]): dict(row)
            for row in (spec.get("identities") or [])
            if isinstance(row, dict) and row.get("id")
        }
        policies = [row for row in (spec.get("policies") or []) if isinstance(row, dict) and row.get("id")]
        if len({str(row["id"]) for row in policies}) != len(policies):
            raise ValueError(f"{name or kind}: a policy id is declared twice")
        hooks = {
            str(row["id"]): dict(row) for row in (spec.get("hooks") or []) if isinstance(row, dict) and row.get("id")
        }
        return cls(
            name=name,
            kind=kind,
            proxy=ProxySpec(
                api_base=str(proxy_raw.get("api_base", "") or ""),
                api_key=api_key,
                timeout=float(proxy_raw["timeout"]) if proxy_raw.get("timeout") is not None else None,
                extras=proxy_protocol_fields(proxy_raw if isinstance(proxy_raw, dict) else {}),
            ),
            models=_models_spec(models_raw, defaults, where=str(name or kind or "infra")),
            model_access=dict(spec.get("model_access") or {}),
            protocol=str(spec.get("protocol") or "").strip(),
            tool_servers=[dict(item) for item in (spec.get("tool_servers") or []) if isinstance(item, dict)],
            artifact_libraries=[dict(item) for item in (spec.get("libraries") or []) if isinstance(item, dict)],
            pipeline=pipeline,
            runtime_engine=dict(spec.get("runtime_engine") or {}),
            raw=data,
            applications=applications,
            providers=_providers_from_document(spec.get("providers")),
            stacks=stacks,
            identities=identities,
            sandboxes=sandboxes,
            memories=memories,
            authorizations={str(row["id"]): dict(row) for row in policies},
            hooks=hooks,
            stores=_stores_from_spec(spec.get("stores"), where=str(name or kind or "infra")),
        )

    def to_document(self) -> dict[str, Any]:
        """Serialize the effective infra model for schema-backed CLI patching.

        Every SecretRef is written back as its ``{secret: ...}`` mapping, as in a manifest.
        """
        proxy: dict[str, Any] = {
            "api_base": self.proxy.api_base,
        }
        if self.proxy.api_key is not None:
            proxy["api_key"] = self.proxy.api_key.to_manifest()
        if self.proxy.timeout is not None:
            proxy["timeout"] = self.proxy.timeout
        proxy.update(self.proxy.extras)
        defaults: dict[str, Any] = {}
        if self.models.default_llm is not None:
            defaults["llm"] = self.models.default_llm
        if self.models.default_embed is not None:
            defaults["embed"] = self.models.default_embed
        models: dict[str, Any] = {
            "allowed": list(self.models.allowed),
            "mappings": dict(self.models.mappings),
            "generation": dict(self.models.generation),
        }
        if self.models.served:
            models["served"] = [dict(row) for row in self.models.served]
        if self.models.router:
            models["router"] = dict(self.models.router)
        if defaults:
            models["defaults"] = defaults
        spec: dict[str, Any] = {
            "proxy": proxy,
            "models": models,
            "model_access": dict(self.model_access),
            "tool_servers": list(self.tool_servers),
            "libraries": list(self.artifact_libraries),
            "endpoints": {str(name): dict(endpoint) for name, endpoint in self.applications.items()},
            "pipeline": self._document_pipeline(),
            "runtime_engine": dict(self.runtime_engine),
        }
        if self.providers:
            spec["providers"] = {str(name): dict(leaf) for name, leaf in self.providers.items()}
        if self.protocol:
            spec["protocol"] = self.protocol
        if self.identities:
            spec["identities"] = [dict(row) for row in self.identities.values()]
        if self.kind == "Sandbox" and self.sandboxes:
            spec = dict(next(iter(self.sandboxes.values())))
        if self.kind == "Memory" and self.memories:
            row = dict(next(iter(self.memories.values())))
            spec = {"url": row["url"], **({"secret": row["secret"]} if "secret" in row else {}), **row["params"]}
        if self.authorizations:
            spec["policies"] = [dict(row) for row in self.authorizations.values()]
        if self.hooks:
            spec["hooks"] = [dict(row) for row in self.hooks.values()]
        if self.stores:
            spec["stores"] = {str(name): dict(row) for name, row in self.stores.items()}
        return {
            "apiVersion": "infra/v1",
            "kind": self.kind or "InfraBundle",
            "metadata": {"name": self.name},
            "spec": _manifest_form(spec),
        }

    def _document_pipeline(self) -> list[dict[str, Any]]:
        """Shared steps, plus cache steps hoisted from leaves for CLI addressing.

        Non-cache leaf steps stay under ``spec.providers`` so an override does
        not clone ``fault_inject`` meant for one leaf onto every leaf.
        """
        interceptors = [dict(item) for item in self.pipeline]
        from mas.runtime.layers.pipeline import is_cache_middleware

        have_cache = any(is_cache_middleware(step) for step in interceptors)
        if have_cache:
            return interceptors
        for leaf in self.providers.values():
            for step in (leaf or {}).get("pipeline") or []:
                if isinstance(step, dict) and is_cache_middleware(step):
                    interceptors.append(dict(step))
                    return interceptors
        return interceptors

    def to_llm_proxy_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "api_base": self.proxy.api_base,
            "default_model": self.models.default_llm,
            "mappings": dict(self.models.mappings),
            "served": [dict(row) for row in self.models.served],
            "allowed": list(self.models.allowed),
            "model_access": dict(self.model_access),
            "pipeline": list(self.pipeline),
        }
        if self.models.router:
            out["router"] = dict(self.models.router)
        if self.proxy.api_key is not None:
            out["api_key"] = self.proxy.api_key
        if self.proxy.timeout is not None:
            out["timeout"] = self.proxy.timeout
        if self.models.generation:
            out["generation"] = dict(self.models.generation)
        if self.protocol:
            out["protocol"] = self.protocol
        out.update(self.proxy.extras)
        return out

    def to_leaf_dict(self) -> dict[str, Any]:
        """Connection fields for one LLMProxy leaf (no shared pipeline)."""
        out = self.to_llm_proxy_dict()
        out.pop("pipeline", None)
        return out
