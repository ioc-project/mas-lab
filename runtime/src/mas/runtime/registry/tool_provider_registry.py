#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool-provider registry — name → provider routing engine.

Plugins register here. Runtime calling is a lookup, not execution:

1. ``register_provider`` — record the plugin (no tool query).
2. ``initialize`` — for ``tools: "*"``, query advertised names and bind them;
   for an explicit list, bind the claimed names (local YAML is listed to
   confirm those names exist; MCP does not query ``tools/list``).

``mas-ctl validate`` never calls ``initialize``. Star claims therefore always
pass verification. Explicit lists can be checked at validate (names in
``spec.tools``). Runtime init does not query ``tools/list`` for an explicit
claim; local YAML is still listed to confirm those names exist.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping
from typing import Any, Dict, List

from mas.runtime.contracts.tool_contract import invoke_call_tool
from mas.runtime.engine.tool_routing import (
    ExplicitToolUnavailableError,
    ProviderClaim,
    UnclaimedToolError,
    build_tool_routes,
    is_star_claim,
)
from mas.runtime.registry.provider_protocol import ToolProvider
from mas.runtime.reliability.classify import safe_exception_text
from mas.runtime.spec.endpoint_usage import usage_connects

logger = logging.getLogger(__name__)

# Connection / list-transport fields live on infra ToolServerRegistry, not
# ToolContract. Overlay providers[] may set the same keys; overlay values win.
_TOOL_SERVER_CONNECTION_KEYS = (
    "url",
    "endpoint",
    "transport",
    "command",
    "args",
    "env",
    "cwd",
    "headers",
    "timeout",
    "follow_pagination",
    "cache_ttl_ms",
    "cache_scope",
)


def _connection_unset(value: Any) -> bool:
    return value is None or value == "" or value == {} or value == []


def index_tool_servers(
    servers: dict[str, Any] | list[Any] | None,
) -> dict[str, dict[str, Any]]:
    """Index infra ``tool_servers[]`` by ``id`` (and ``name`` when distinct)."""
    indexed: dict[str, dict[str, Any]] = {}
    items: list[Any]
    if isinstance(servers, dict) and isinstance(servers.get("tool_servers"), list):
        items = list(servers["tool_servers"])
    elif isinstance(servers, dict):
        items = []
        for key, value in servers.items():
            if not isinstance(value, dict):
                continue
            payload = dict(value)
            indexed[str(key)] = payload
            items.append(payload)
    else:
        items = list(servers or [])
    for item in items:
        if not isinstance(item, dict):
            continue
        payload = dict(item)
        for key in (payload.get("id"), payload.get("name")):
            ident = str(key or "").strip()
            if ident:
                indexed[ident] = payload
    return indexed


def apply_tool_server_defaults(
    provider: dict[str, Any],
    servers: dict[str, Any] | list[Any] | None,
) -> dict[str, Any]:
    """Fill unset connection fields from a matching infra tool-server.

    Match is ``providers[].name`` → ``tool_servers[].id`` (or ``name``).
    Keys already set on the provider win over the matching infra server.
    """
    if not provider:
        return provider
    indexed = index_tool_servers(servers)
    if not indexed:
        return provider
    ident = str(provider.get("name") or "").strip()
    server = indexed.get(ident)
    if not server:
        return provider
    out = dict(provider)
    for key in _TOOL_SERVER_CONNECTION_KEYS:
        if key not in server:
            continue
        if _connection_unset(out.get(key)):
            out[key] = server[key]
    if _connection_unset(out.get("url")) and not _connection_unset(server.get("endpoint")):
        out["url"] = server["endpoint"]
    from mas.runtime.secrets.manifest import check_manifest

    check_manifest(out)  # removed keys, header secrets, URL credentials
    return out


def provider_origin(provider: Any) -> str:
    origin = str(getattr(provider, "origin", "") or "")
    kind = str(getattr(provider, "kind", "") or "")
    if origin == "local" or kind == "local":
        return "local"
    return "external"


def provider_name(provider: Any) -> str:
    return str(getattr(provider, "provider_name", None) or provider.__class__.__name__)


def _tool_names(specs: list[dict[str, Any]] | None) -> tuple[str, ...]:
    return tuple(str(s.get("name") or "") for s in (specs or []) if isinstance(s, Mapping) and s.get("name"))


def _as_spec_list(value: Any, handler: Any = None) -> list[dict[str, Any]]:
    """The listing a provider returned, as a list of specs. A generator is consumed once.

    A provider that returns something else (a mapping, a string, entries that are not mappings) is
    named in a warning, once per pass, and contributes only the well-formed specs.
    """
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        logger.warning("Provider %s listed tools as %s, not a list; ignoring it", handler, type(value).__name__)
        return []
    try:
        entries = value if isinstance(value, list) else list(value)
    except TypeError:
        logger.warning("Provider %s listed tools as %s, not a list; ignoring it", handler, type(value).__name__)
        return []
    specs = [dict(spec) for spec in entries if isinstance(spec, Mapping)]
    if len(specs) != len(entries):
        logger.warning(
            "Provider %s listed %d entries that are not tool specs; ignoring them", handler, len(entries) - len(specs)
        )
    return specs


class ToolProviderRegistry:
    """Registry mapping tool names to the provider plugin that owns them."""

    def __init__(self) -> None:
        self._providers: List[Any] = []
        self._routes: dict[str, Any] | None = None

    def register_provider(self, provider: ToolProvider) -> None:
        """Step 1: register a plugin. Does not query tools."""
        can_call = any(callable(getattr(provider, name, None)) for name in ("acall_tool", "call_tool"))
        if not callable(getattr(provider, "list_tools", None)) or not can_call:
            raise TypeError(f"Provider must implement list_tools and acall_tool (or call_tool), got {type(provider)}")
        self._providers.append(provider)
        self._routes = None
        logger.debug("Registered tool provider: %s", provider_name(provider))

    def unregister_provider(self, provider: ToolProvider) -> None:
        if provider in self._providers:
            self._providers.remove(provider)
            self._routes = None
            logger.debug("Unregistered tool provider: %s", provider_name(provider))

    def invalidate(self) -> None:
        """Drop the name map so the next list/call re-runs initialize."""
        self._routes = None
        for provider in self._providers:
            drop = getattr(provider, "invalidate", None)
            if callable(drop):
                drop()

    def providers(self) -> List[ToolProvider]:
        return list(self._providers)

    def close(self) -> None:
        """Close each provider that holds a connection; a failure does not stop the others."""
        for provider in self._providers:
            closer = getattr(provider, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    logger.warning("tool provider %r did not close", provider, exc_info=True)

    def advertised_names_by_provider(self) -> dict[str, tuple[str, ...]]:
        """Tool names each provider currently routes, grouped by provider name."""
        buckets: dict[str, list[str]] = {}
        for name, route in (self._routes or {}).items():
            sid = str(route.provider_name or "")
            token = str(name or "").strip()
            if sid and token:
                buckets.setdefault(sid, []).append(token)
        return {sid: tuple(names) for sid, names in buckets.items()}

    def local_provider(self) -> Any | None:
        for provider in self._providers:
            if provider_origin(provider) == "local":
                return provider
        return None

    def has_external_providers(self) -> bool:
        return any(provider_origin(p) == "external" for p in self._providers)

    def has_tools(self) -> bool:
        if self._routes is not None:
            return bool(self._routes)
        return any(bool(getattr(p, "has_tools", lambda: True)()) for p in self._providers)

    def initialize(self, *, ctx: Any = None) -> None:
        """Step 2: bind names. Star providers are queried now; explicit lists skip that query."""
        if self._routes is not None:
            return
        local = self.local_provider()
        local_specs = local.list_tools(ctx=ctx) if local is not None else []
        local_names = [n for n in _tool_names(local_specs) if n]
        self._routes = build_tool_routes(local_names, self._provider_claims(local_names, ctx=ctx))

    def _discover_advertised(self, provider: Any, name: str, *, ctx: Any = None) -> tuple[str, ...]:
        discover = getattr(provider, "discover_tools", None) or provider.list_tools
        try:
            advertised_specs = discover(ctx=ctx) or []
        except Exception as exc:
            shown = safe_exception_text(exc)
            logger.error("Error discovering tools from provider %s: %s", name, shown)
            raise RuntimeError(
                f"provider {name!r} advertised tools: '*' but discovery failed; refusing local fallback: {shown}"
            ) from exc
        return _tool_names(advertised_specs)

    def _verify_explicit(self, provider: Any, name: str, claimed: tuple[str, ...], *, ctx: Any = None) -> None:
        """Confirm an explicit list is available. Uses list_tools, not discover_tools."""
        try:
            available = set(_tool_names(provider.list_tools(ctx=ctx) or []))
        except Exception as exc:
            raise ExplicitToolUnavailableError(
                f"provider {name!r} claims {list(claimed)} but availability check failed: {safe_exception_text(exc)}"
            ) from exc
        missing = [n for n in claimed if n not in available]
        if missing:
            listed = ", ".join(repr(n) for n in missing)
            raise ExplicitToolUnavailableError(f"provider {name!r} claims tools not available: {listed}")

    def _provider_claims(self, local_names: list[str], *, ctx: Any = None) -> list[ProviderClaim]:
        has_external = self.has_external_providers()
        external_claims: list[ProviderClaim] = []
        local_claims: list[ProviderClaim] = []
        for provider in self._providers:
            if provider_origin(provider) == "local":
                continue
            name = provider_name(provider)
            claim = getattr(provider, "tools_claim", "*")
            if getattr(provider, "has_tool_selection", False):
                advertised = self._discover_advertised(provider, name, ctx=ctx)
                claim = advertised
            elif is_star_claim(claim):
                advertised = self._discover_advertised(provider, name, ctx=ctx)
            else:
                advertised = tuple(
                    str(n) for n in (claim if not isinstance(claim, str) else (claim,)) if n and n != "*"
                )
                self._verify_explicit(provider, name, advertised, ctx=ctx)
            external_claims.append(
                ProviderClaim(
                    name=name,
                    advertised=advertised,
                    claim=claim,
                    handler=provider,
                    origin="external",
                )
            )
        externally_claimed = {name for claim in external_claims for name in claim.advertised}
        for provider in self._providers:
            if provider_origin(provider) != "local":
                continue
            name = provider_name(provider)
            claim = getattr(provider, "tools_claim", "*")
            if has_external and is_star_claim(claim):
                advertised = tuple(n for n in local_names if n and n not in externally_claimed)
                claim = advertised
            else:
                advertised = (
                    tuple(n for n in local_names if n)
                    if is_star_claim(claim)
                    else tuple(str(n) for n in (claim if not isinstance(claim, str) else (claim,)) if n and n != "*")
                )
                if not is_star_claim(getattr(provider, "tools_claim", "*")):
                    self._verify_explicit(provider, name, advertised, ctx=ctx)
            local_claims.append(
                ProviderClaim(
                    name=name,
                    advertised=advertised,
                    claim=claim,
                    handler=provider,
                    origin="local",
                )
            )
        return external_claims + local_claims

    def _spec_from_handler(
        self, handler: Any, tool_name: str, *, ctx: Any = None, pass_cache: dict[tuple[int, str], Any] | None = None
    ) -> dict[str, Any] | None:
        """The spec of one routed name.

        ``pass_cache`` holds what each provider answered in this pass, so a pass asks a
        provider once however many names route to it (a refused listing is then refused
        once, not once per name).
        """
        cache = pass_cache if pass_cache is not None else {}
        key = (id(handler), "list")
        if key not in cache:
            try:
                listed = handler.list_tools(ctx=ctx)
            except Exception as exc:
                logger.error("Error listing tools from provider %s: %s", handler, safe_exception_text(exc))
                listed = []
            cache[key] = _as_spec_list(listed, handler)
        for spec in cache[key]:
            if str(spec.get("name") or "") == tool_name:
                return self._with_advertised_schema(handler, spec, ctx=ctx, pass_cache=cache)
        return None

    @staticmethod
    def _with_advertised_schema(
        handler: Any, spec: dict[str, Any], *, ctx: Any = None, pass_cache: dict[tuple[int, str], Any] | None = None
    ) -> dict[str, Any]:
        """Give the model real parameters for an explicitly claimed tool.

        An explicit claim routes by name without asking the server, so its
        ``list_tools`` entry has an empty schema. When the spec is built for the
        model, ask the provider's own advertisement (``discover_tools``) for that
        tool. A failed lookup keeps the bare entry.
        """
        params = spec.get("parameters")
        if params and (params.get("properties") or params.get("required")):
            return spec
        discover = getattr(handler, "discover_tools", None)
        if not callable(discover):
            return spec
        cache = pass_cache if pass_cache is not None else {}
        key = (id(handler), "discover")
        if key not in cache:
            try:
                found_list = discover(ctx=ctx)
            except Exception:  # noqa: BLE001 - the bare entry still routes
                logger.debug("schema lookup failed for tool %r", spec.get("name"), exc_info=True)
                found_list = []
            cache[key] = _as_spec_list(found_list, handler)
        for found in cache[key]:
            if str(found.get("name") or "") == str(spec.get("name") or ""):
                return found
        return spec

    def list_tools(self, *, ctx: Any = None) -> List[Dict[str, Any]]:
        """Return the spec for each routed name from its owning provider."""
        self.initialize(ctx=ctx)
        out: List[Dict[str, Any]] = []
        seen: set[str] = set()
        pass_cache: dict[tuple[int, str], Any] = {}
        for name, route in (self._routes or {}).items():
            if not name or name in seen:
                continue
            if route.handler is None:
                continue
            routed = self._spec_from_handler(route.handler, name, ctx=ctx, pass_cache=pass_cache)
            if routed:
                out.append(routed)
                seen.add(name)
        return out

    async def acall_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        ctx: Any = None,
        user: str = "",
        **kwargs: Any,
    ) -> Any:
        """Async twin of :meth:`call_tool`. Prefers ``acall_tool`` on the owner."""
        self.initialize(ctx=ctx)
        route = (self._routes or {}).get(tool_name)
        if route is None or route.handler is None:
            if self.has_external_providers():
                raise UnclaimedToolError(
                    f"using tools not claimed by any provider: {tool_name!r}. "
                    "Claim it on a provider plugin, or reintroduce in-process with a kind: local overlay."
                )
            raise UnclaimedToolError(f"Tool {tool_name!r} is not registered with any provider")
        from mas.runtime.engine.tool_workers import arun_sync_tool, provider_ctx

        acall = getattr(route.handler, "acall_tool", None)
        if callable(acall):
            result = acall(tool_name, arguments, ctx=provider_ctx(route.handler, ctx), user=user, **kwargs)
            if inspect.isawaitable(result):
                return await result
            return result
        return await arun_sync_tool(
            invoke_call_tool,
            route.handler.call_tool,
            tool_name,
            arguments,
            owner=route.handler,
            ctx=ctx,
            user=user,
            **kwargs,
        )


def iter_provider_specs(manifest_content: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Yield ``providers[]`` from a raw or merged agent manifest.

    Merged agents keep providers on ``spec.providers``. Top-level ``providers``
    is a fallback. When both are present, entries are unioned by ``name`` and
    the spec entry wins.
    """
    if not manifest_content:
        return []
    spec_block = manifest_content.get("spec") or {}
    spec_list = list(spec_block.get("providers") or []) if isinstance(spec_block, dict) else []
    top = list(manifest_content.get("providers") or [])
    if spec_list and top:
        by_name: dict[str, dict[str, Any]] = {}
        unnamed: list[dict[str, Any]] = []
        for item in top + spec_list:
            if not isinstance(item, dict):
                continue
            ident = str(item.get("name") or "").strip()
            if ident:
                by_name[ident] = item
            else:
                unnamed.append(item)
        return unnamed + list(by_name.values())
    raw = spec_list or top
    return [item for item in raw if isinstance(item, dict)]


def tool_provider_class(kind: str) -> type:
    """Resolve ``spec.providers[].kind`` through the plugin URN registry."""
    from mas.runtime.registry import get_registry

    info = get_registry().resolve_by_type("tool_provider", kind)
    if info is None:
        raise KeyError(f"no tool_provider plugin registered for kind {kind!r}")
    return info.load_class()


def providers_from_manifest(
    manifest_content: dict[str, Any] | None,
    *,
    tool_servers: dict[str, Any] | list[Any] | None = None,
) -> list[Any]:
    """Instantiate tool providers from infra dependencies.

    The implicit local server is the default. A usable non-local server
    replaces it. An explicit local server with a ``tools`` claim re-adds
    local alongside. Deployment-only servers are not clients.

    Existing provider declarations are retained only for internal callers that
    bypass manifest validation. ``tool_servers`` may be the resolved infra
    index (id → item) or a ToolServerRegistry manifest.
    """
    specs = iter_provider_specs(manifest_content)
    if specs and "mcp_tools" in ((manifest_content or {}).get("spec") or {}):
        raise ValueError("spec.mcp_tools cannot be combined with legacy providers; use ToolServerRegistry")
    if specs:
        providers: list[Any] = []
        for spec in specs:
            merged = apply_tool_server_defaults(spec, tool_servers)
            kind = str(merged.get("kind") or merged.get("type") or "").strip()
            if not kind:
                raise ValueError("spec.providers entry is missing kind")
            cls = tool_provider_class(kind)
            factory = getattr(cls, "from_provider_spec", None)
            providers.append(factory(merged) if callable(factory) else cls())
        return providers

    if isinstance(tool_servers, dict) and isinstance(tool_servers.get("tool_servers"), list):
        server_items = list(tool_servers["tool_servers"])
    elif isinstance(tool_servers, dict):
        server_items = list(tool_servers.values())
    else:
        server_items = list(tool_servers or [])

    agent_spec = (manifest_content or {}).get("spec") or {}
    if "mcp_tools" in agent_spec:
        selections = agent_spec["mcp_tools"]
        if not isinstance(selections, list):
            raise ValueError("spec.mcp_tools must be a list")
        indexed = index_tool_servers(server_items)
        selected = [
            item for item in server_items if isinstance(item, dict) and str(item.get("protocol") or "").lower() != "mcp"
        ]
        seen: set[str] = set()
        for selection in selections:
            if not isinstance(selection, dict):
                raise ValueError("spec.mcp_tools entries must be objects")
            name = str(selection.get("server_ref") or "")
            server = indexed.get(name)
            if server is None or str(server.get("protocol") or "").lower() != "mcp":
                raise ValueError(f"Unknown MCP server reference: {name!r}")
            if not usage_connects(server.get("usage")):
                raise ValueError(f"MCP server {name!r} is not configured for connections")
            if name in seen:
                raise ValueError(f"Duplicate MCP server selection: {name!r}")
            seen.add(name)
            include = selection.get("include")
            if not isinstance(include, dict) or set(include) - {"names", "prefixes"}:
                raise ValueError(f"MCP server {name!r} requires an include selection")
            for key, values in include.items():
                if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
                    raise ValueError(f"MCP include.{key} must contain nonempty strings")
            selected.append({**server, "tool_selection": include})
        server_items = selected

    from mas.runtime.registry import get_registry

    collected: list[Any] = []
    kinds: set[str] = set()
    for entry in get_registry().get_by_category("tool_provider"):
        variant = entry.default
        if variant is None or variant.missing_requires():
            continue
        cls = variant.load_class()
        kind = str(getattr(cls, "kind", "") or "")
        if kind:
            kinds.add(kind)
        factory = getattr(cls, "from_tool_servers", None)
        if callable(factory):
            collected.extend(list(factory(server_items) or []))
    for server in server_items:
        if not isinstance(server, dict):
            continue
        if not usage_connects(server.get("usage")):
            continue
        protocol = str(server.get("protocol") or "").lower()
        if protocol and protocol not in kinds:
            ident = str(server.get("id") or server.get("name") or "").strip()
            where = f"tool server {ident!r}" if ident else "tool server"
            raise ValueError(f"{where} protocol {protocol!r} has no registered provider")
    external = [item for item in collected if str(getattr(item, "kind", "") or "") != "local"]
    local_ones = [item for item in collected if str(getattr(item, "kind", "") or "") == "local"]
    if external:
        return external + local_ones
    if local_ones:
        return local_ones
    default_kind = get_registry().default_for("tool_provider") or "local"
    cls = tool_provider_class(default_kind)
    if default_kind == "local":
        return [cls(name="local", implicit=True)]
    return [cls()]
