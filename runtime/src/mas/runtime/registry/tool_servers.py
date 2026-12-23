#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Route tool calls across provider plugins.

This module is a façade over :class:`ToolProviderRegistry`: register plugins
from ``spec.providers[]``, then dispatch by name. It does not execute tools.
``kind`` on ``spec.providers[]`` is resolved through the plugin URN registry.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from mas.runtime.contracts.engine import capabilities_of
from mas.runtime.contracts.tool_provider import ManifestToolLoadError, ToolProvider
from mas.runtime.contracts.user_communication_contract import HITLContract, UserIOContract
from mas.runtime.registry.tool_provider_registry import (
    ToolProviderRegistry,
    provider_origin,
    tool_provider_class,
)
from mas.runtime.registry.tool_routes import UnclaimedToolError
from mas.runtime.state.registry import DeclaresTools
from mas.runtime.system_plugins.contract import SystemPluginHost

__all__ = [
    "ManifestToolLoadError",
    "ManifestToolProvider",
    "build_manifest_tool_provider",
    "attach_manifest_tools",
    "attach_manifest_tools_to_instance",
]


def _default_local_provider() -> Any:
    return tool_provider_class("local")()


class ManifestToolProvider:
    """Name → provider dispatcher. Execution stays in the owning plugin."""

    seals_own_ctx = True  # the registry seals per provider; each tool gets the same ctx anywhere

    def __init__(
        self,
        overlay_providers: Optional[list[ToolProvider]] = None,
        *,
        declared: tuple[str, ...] | None = None,
        required: tuple[str, ...] = (),
    ) -> None:
        self._registry = ToolProviderRegistry(declared=declared, required=required)
        providers = [_default_local_provider()] if overlay_providers is None else list(overlay_providers)
        for provider in providers:
            self._registry.register_provider(provider)

    def initialize(self, *, ctx: Any = None) -> None:
        """Runtime init: discover ``*`` claims and verify explicit lists."""
        self._registry.initialize(ctx=ctx)

    def _local_provider(self) -> Any | None:
        return self._registry.local_provider()

    @property
    def _tool_instances(self) -> list[Any]:
        local = self._local_provider()
        return list(getattr(local, "_tool_instances", []) or []) if local is not None else []

    @property
    def _overlay_providers(self) -> list[Any]:
        return self._registry.providers()

    def has_tools(self) -> bool:
        return self._registry.has_tools()

    def tool_timeout_s(self, tool_name: str, *, ctx: Any = None) -> float | None:
        """The ``timeout_seconds`` a local tool declares (its ``kind: Tool`` manifest or its own hint), or ``None``."""
        local = self._local_provider()
        lookup = getattr(local, "tool_timeout_s", None)
        return lookup(tool_name, ctx=ctx) if callable(lookup) else None

    def tool_hook(self, tool_name: str, hook: str, *, ctx: Any = None) -> Any | None:
        """An optional per-tool hook (``cache_key``, ``may_cache_result``, ...), or ``None``.

        Looked up on the tool object when its provider can name it (``tool_instance``), else on the provider.
        """
        handler = self._registry.handler_for(tool_name, ctx=ctx)
        if handler is None:
            return None
        find = getattr(handler, "tool_instance", None)
        target = (find(tool_name, ctx=ctx) if callable(find) else None) or handler
        found = getattr(target, hook, None)
        return found if callable(found) else None

    def declare_tools(self, registry: Any, *, agent_id: str = "") -> None:
        """Walk overlay providers; a Stateful tool opts in, ToolContract does not change."""
        for provider in self._registry.providers():
            if isinstance(provider, DeclaresTools):
                provider.declare_tools(registry, agent_id=agent_id)

    def close(self) -> None:
        """End the connections the providers hold: the engine calls this when its session stops."""
        self._registry.close()

    def advertised_names_by_provider(self) -> dict[str, tuple[str, ...]]:
        return self._registry.advertised_names_by_provider()

    def system_plugins(self) -> SystemPluginHost | None:
        """System plugins the local provider bound, or ``None`` when it is not selected or binds none."""
        local = self._local_provider()
        return getattr(local, "system_plugins", None)

    def _add_instance(self, instance: Any, manifest_contract: dict[str, Any] | None) -> None:
        local = self._local_provider()
        if local is None:
            raise ManifestToolLoadError("local tool provider is not selected by the active infra dependencies")
        local._add_instance(instance, manifest_contract)
        self._registry.invalidate()

    def list_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        from mas.runtime.contracts.session_handles import current_spec_for_advertise
        from mas.runtime.spec.tool_refs import disabled_tool_names

        tools = self._registry.list_tools(ctx=ctx)
        spec = current_spec_for_advertise(ctx)
        disabled = disabled_tool_names(spec)
        if not disabled:
            return tools
        return [tool for tool in tools if str(tool.get("name") or "") not in disabled]

    def list_openai_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        """OpenAI wire tools. Extra advertise keys (semantics, meta, …) stay off the payload."""
        out: list[dict[str, Any]] = []
        for spec in self.list_tools(ctx=ctx):
            name = str(spec.get("name") or "")
            if not name or (spec.get("meta") or {}).get("model_visible") is False:  # a tool for a state machine only
                continue
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": str(spec.get("description") or f"Invoke tool {name}."),
                        "parameters": spec.get("parameters") or {"type": "object", "properties": {}},
                    },
                }
            )
        return out

    async def aprobe_tool(self, tool_name: str, arguments: dict[str, Any], *, ctx: Any = None) -> Any:
        """Call a tool even though the running spec disabled it, to see whether it works again.

        Not a model call. The disabled-tool gate of :meth:`call_tool` is for the model; a layer that took the
        tool away is the one that may try it.
        """
        try:
            return await self._registry.acall_tool(tool_name, arguments, ctx=ctx, user="")
        except UnclaimedToolError:
            raise ManifestToolLoadError(f"Tool {tool_name!r} not found in manifest or overlays") from None

    async def acall_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ctx: Any = None,
        user: str = "",
        **kwargs: Any,
    ) -> Any:
        from mas.runtime.contracts.session_handles import current_spec_for_advertise
        from mas.runtime.spec.tool_refs import disabled_tool_names

        if tool_name in disabled_tool_names(current_spec_for_advertise(ctx)):
            raise ManifestToolLoadError(f"tool {tool_name!r} is disabled in the current spec revision")
        try:
            return await self._registry.acall_tool(tool_name, arguments, ctx=ctx, user=user, **kwargs)
        except UnclaimedToolError:
            if self._registry.has_external_providers():
                raise
            raise ManifestToolLoadError(f"Tool {tool_name!r} not found in manifest or overlays") from None


def build_manifest_tool_provider(
    tools_spec: list[Any],
    manifest_dir: Path,
    *,
    app_root: Path | None = None,
    system_plugins: Iterable[str] = (),
    spec: dict[str, Any] | None = None,
    agent_id: str = "",
    bind_scope: str = "",
    hitl_contract: HITLContract | None = None,
    user_io_contract: UserIOContract | None = None,
    overlay_providers: Optional[list[ToolProvider]] = None,
    **containment_kw: Any,
) -> ManifestToolProvider:
    """Load ``spec.tools`` via the local plugin, then wrap with the generic router."""
    overlay = [_default_local_provider()] if overlay_providers is None else list(overlay_providers)
    local = next((p for p in overlay if provider_origin(p) == "local"), None)
    if local is None:
        local = _default_local_provider()
        overlay.append(local)
    load = getattr(local, "load_spec_tools", None)
    has_remote = any(provider_origin(p) == "external" for p in overlay)
    if callable(load):
        load(
            tools_spec,
            manifest_dir,
            remote_names_ok=has_remote,
            app_root=app_root,
            system_plugins=system_plugins,
            spec=spec,
            agent_id=agent_id,
            bind_scope=bind_scope,
            hitl_contract=hitl_contract,
            user_io_contract=user_io_contract,
            **containment_kw,
        )
    from mas.runtime.spec.tool_refs import tool_entry_name

    declared = tuple(
        name
        for item in tools_spec
        if not (isinstance(item, dict) and item.get("kind") == "system")
        and (name := tool_entry_name(item, base_dir=manifest_dir))
    )
    return ManifestToolProvider(
        overlay_providers=overlay,
        declared=declared,
        required=tuple(getattr(local, "deferred_tool_names", ()) or ()),
    )


def attach_manifest_tools(
    engine: Any,
    manifest: dict | None,
    manifest_dir: Path | None,
    *,
    app_root: Path | None = None,
    **provider_kw: Any,
) -> ManifestToolProvider | None:
    """Load ``spec.tools`` and attach the routed provider to the engine."""
    from mas.runtime.spec.tool_refs import tools_with_resolved_names

    spec = (manifest or {}).get("spec") or {}
    overlay_providers = provider_kw.pop("overlay_providers", None)
    ctx = provider_kw.pop("ctx", None)
    if ctx is not None:
        from mas.runtime.contracts.session_handles import current_spec_for_advertise
        from mas.runtime.system_plugins.grants import is_spawn_subagent_enabled, spawn_subagent_params

        spec = current_spec_for_advertise(ctx, spec)
        ctx.handles.current_spec = spec
        spawn_params = spawn_subagent_params(spec)
        ctx.handles.allow_subagent_spawning = is_spawn_subagent_enabled(spec)
        ctx.handles.subagent_templates = list((spawn_params or {}).get("templates") or [])
    if manifest_dir is None and spec.get("tools"):
        raise ManifestToolLoadError("manifest_dir is required when spec.tools is non-empty")
    tools = (
        tools_with_resolved_names(list(spec.get("tools") or []), manifest_dir)
        if manifest_dir
        else list(spec.get("tools") or [])
    )
    active_providers = list(overlay_providers or [])
    has_external = any(provider_origin(p) == "external" for p in active_providers)
    has_local = overlay_providers is None or any(provider_origin(p) == "local" for p in active_providers)
    tools_dir = provider_kw.get("tools_dir")
    discovers_local_tools = bool(
        has_local and tools_dir and Path(tools_dir).is_dir() and any(Path(tools_dir).rglob("*.tool.yaml"))
    )
    skills = list(spec.get("skills") or [])
    provider_kw.setdefault("skills_spec", skills)
    if not (tools or spec.get("system_plugins") or has_external or skills or discovers_local_tools):
        return None

    provider_kw.setdefault("spec", spec)
    provider = build_manifest_tool_provider(
        tools,
        manifest_dir or Path("."),
        app_root=app_root or manifest_dir,
        overlay_providers=overlay_providers,
        **provider_kw,
    )
    bound = provider.system_plugins()
    if bound is not None:
        # a host contract that was on the engine before the plugins were bound moves under the plugin that owns it
        adopters = [adopt for row in bound if callable(adopt := getattr(row.state, "adopt", None))]
        contracts = tuple(
            contract
            for contract in getattr(engine, "engine_tool_contracts", ())
            if not any(adopt(contract) for adopt in adopters)
        )
        engine.engine_tool_contracts = (*contracts, bound.engine_tool_contract())
        shared = bound.state_for_capability("delegation")
        wired = getattr(engine, "delegation", None)
        if (
            shared is not None
            and wired is not None
            and wired is not shared
            and callable(getattr(shared, "adopt_wiring", None))
        ):
            # delegation was wired before the plugins were bound: the plugin's instance takes over
            shared.adopt_wiring(wired)
            engine.delegation = shared
    provider.initialize(ctx=ctx)
    engine.tool_provider = provider
    if "tools" in capabilities_of(engine):
        engine.manifest_dir = manifest_dir
    return provider


def attach_manifest_tools_to_instance(
    instance: Any,
    manifest: dict | None,
    manifest_dir: Path | None,
    *,
    app_root: Path | None = None,
    **provider_kw: Any,
) -> ManifestToolProvider | None:
    engine = getattr(getattr(instance, "driver", None), "engine", None)
    if engine is None:
        return None
    ctx = getattr(getattr(instance, "driver", None), "ctx", None)
    provider = attach_manifest_tools(engine, manifest, manifest_dir, app_root=app_root, ctx=ctx, **provider_kw)
    if provider is not None:
        config = instance.kernel.config
        provider.declare_tools(config.state, agent_id=config.agent_id)
    return provider
