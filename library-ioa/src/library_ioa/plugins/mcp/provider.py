#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""MCP tool provider built from an infra ``ToolServerRegistry`` entry."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from mas.library.standard.lib.comm.text import safe_text
from mas.runtime.contracts.agent_comm import LayerRefusal
from mas.runtime.contracts.tool_provider import ToolProvider
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import Probe, timed_probe, typed_failure, typed_requested
from mas.runtime.spec.endpoint_usage import usage_connects

from library_ioa.plugins.mcp.client import MCPClient
from library_ioa.plugins.mcp.client.wrapper import MCPClientWrapper, run_sync
from library_ioa.plugins.mcp.contract import as_mas_tool_result, as_mas_tool_spec
from library_ioa.plugins.mcp.layer import MCP_CARRIER
from library_ioa.plugins.mcp.spec import MCPProviderSpec, http_params, slim_params
from library_ioa.utils import mcp_error_text, translate_mcp_error

logger = logging.getLogger(__name__)


def _http_inner(binding: MCPProviderSpec) -> Any:
    """The http transport under an MCP layer, for a streamable-http server. SSE and stdio carry their own."""
    if not binding.url or binding.transport not in {"streamable-http", "http"}:
        return None
    try:
        from mas.runtime.layers.compose import LayerLoadError, apply_layer
    except ImportError:
        return None
    params = http_params(binding.url, binding.headers, binding.timeout)
    try:
        transport = apply_layer(None, {"layer": "http", "for": ["tool"], "params": params})
    except LayerLoadError:
        return None
    transport.carrier = MCP_CARRIER  # what the layers between this transport and the MCP layer may put on it
    return transport


def _slim_inner(binding: MCPProviderSpec) -> Any:
    """The SLIM transport under an MCP layer, for a ``slim://`` url. The row's ``slim`` block names the node."""
    from mas.runtime.layers.compose import apply_layer

    if not binding.slim:
        raise ValueError(
            f"MCP server {binding.name!r}: a slim:// url needs a 'slim' block (node url, identity, secret)"
        )
    params = slim_params(binding.url or "", binding.slim, binding.name)
    return apply_layer(None, {"layer": "slim", "for": ["tool"], "params": params})


def _protocol_steps(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The protocol-role steps of the row's pipeline other than ``mcp`` and ``http`` themselves (identity, ...)."""
    if not spec.get("pipeline"):
        return []
    from mas.runtime.layers.compose import filter_pipeline_for_kind, layer_id, layer_role

    named = [
        step for step in filter_pipeline_for_kind(spec.get("pipeline"), "tool") if layer_id(step) not in {"mcp", "http"}
    ]
    return [step for step in named if layer_role(step) == "protocol"]


def _under_protocol(inner: Any, spec: dict[str, Any]) -> Any:
    """Apply the protocol-role steps of the row's pipeline (other than ``mcp`` itself) over the http transport.

    A layer that belongs below the MCP layer (authorizing the requests, taking part in session setup) is named in
    the tool-server row's ``pipeline``. Lowest priority goes first, so each wraps what is below it.
    """
    # only a step that declares itself a protocol-role layer is applied here, and ``apply_layer`` raises when one
    # does not load; any other step is left as on a row without it
    steps = _protocol_steps(spec)
    if not steps:
        return inner
    from mas.runtime.layers.compose import apply_layer, order_steps

    for step in reversed(order_steps(steps)):
        # a tool-server row carries tool calls only: a layer that also declares ``llm`` must not take this transport
        # for an LLM one (the identity layer picks its protocol, and the session hook of MCP, from the first kind)
        inner = apply_layer(inner, {**step, "for": ["tool"]})
    return inner


_HTTP_TRANSPORTS = {"streamable-http", "http"}
_SSE_TRANSPORTS = {"sse"}


class MCPClientFactory:
    """Build an MCP client from a normalized provider spec."""

    def __init__(self, spec: MCPProviderSpec) -> None:
        self.spec = spec

    def create_client(self) -> MCPClientWrapper:
        transport = self.spec.transport
        if transport in _HTTP_TRANSPORTS | _SSE_TRANSPORTS:
            if not self.spec.url:
                raise ValueError("MCP HTTP/SSE provider requires url")
            return MCPClientWrapper(
                MCPClient(
                    url=self.spec.url,
                    transport="sse" if transport in _SSE_TRANSPORTS else "streamable-http",
                    headers=self.spec.headers,
                    timeout=self.spec.timeout,
                    follow_pagination=self.spec.follow_pagination,
                    cache_ttl_ms=self.spec.cache_ttl_ms,
                    cache_scope=self.spec.cache_scope,
                )
            )
        if self.spec.command:
            return MCPClientWrapper(
                MCPClient(
                    command=self.spec.command,
                    args=list(self.spec.args),
                    env=self.spec.env,
                    cwd=self.spec.cwd,
                    timeout=self.spec.timeout,
                    transport="stdio",
                    follow_pagination=self.spec.follow_pagination,
                    cache_ttl_ms=self.spec.cache_ttl_ms,
                    cache_scope=self.spec.cache_scope,
                )
            )
        raise ValueError("MCP provider requires either command or url metadata")


class MCPToolProvider(ToolProvider):
    """MCP adapter: discover/list/call via an MCP client. Runtime only routes names here."""

    origin = "external"
    kind = "mcp"

    def __init__(
        self,
        client_wrapper: MCPClientWrapper,
        *,
        provider_name: str = "mcp",
        tools_claim: str | list[str] | tuple[str, ...] | None = "*",
        timeout: float | None = None,
        inner: Any = None,
        typed_errors: bool = False,
    ) -> None:
        self._client = client_wrapper
        self.inner = inner
        # off: a failed call answers the error dict (as always). on: a failure of the transport is raised, typed, with
        # ``sent`` saying whether the request left, so a route stage can fail over.
        self.typed_errors = typed_errors
        self.provider_name = provider_name
        self.timeout = timeout
        if tools_claim is None or tools_claim == "*":
            self.tools_claim: str | tuple[str, ...] = "*"
        elif isinstance(tools_claim, str):
            self.tools_claim = (tools_claim,)
        else:
            self.tools_claim = tuple(str(n) for n in tools_claim)

    @classmethod
    def protocol_layers(cls, spec: dict[str, Any] | None) -> list[dict[str, Any]]:
        from library_ioa.plugins.mcp.layer import McpLayer

        return McpLayer.protocol_layers(spec)

    @classmethod
    def from_provider_spec(cls, spec: dict[str, Any]) -> "MCPToolProvider":
        """Build a provider from a normalized MCP infra server entry.

        ``protocol: mcp`` plus a url is sugar for ``[http, mcp]``.
        """
        from library_ioa.plugins.mcp.layer import McpLayer

        binding = MCPProviderSpec.from_dict(spec)
        inner = _slim_inner(binding) if binding.transport == "slim" else _http_inner(binding)
        if inner is None or binding.transport == "slim":
            carried = _protocol_steps(spec)
            if carried:  # a row that names a layer its transport cannot carry is refused, never run without it
                from mas.runtime.layers.compose import layer_id

                raise ValueError(
                    f"MCP server {binding.name!r}: transport {binding.transport!r} cannot carry the layer "
                    f"{layer_id(carried[0])!r} its pipeline names (only streamable-http can)"
                )
        if inner is not None:
            if binding.transport != "slim":
                inner = _under_protocol(inner, spec)
            layer = McpLayer.wrap(inner, spec)
            return cls(
                layer.wrapper,
                provider_name=binding.name,
                tools_claim=binding.tools,
                timeout=binding.timeout,
                inner=layer,
                typed_errors=bool(binding.params.get("typed_errors", False)),
            )
        client = MCPClientFactory(binding).create_client()
        return cls(
            client,
            provider_name=binding.name,
            tools_claim=binding.tools,
            timeout=binding.timeout,
            typed_errors=bool(binding.params.get("typed_errors", False)),
        )

    @classmethod
    def from_tool_servers(cls, server_items: list[Any]) -> list["MCPToolProvider"]:
        """Build one provider per usable MCP infra server."""
        providers: list[MCPToolProvider] = []
        seen: set[str] = set()
        for server in server_items:
            if not isinstance(server, dict):
                continue
            if str(server.get("protocol") or "").lower() != "mcp":
                continue
            if not usage_connects(server.get("usage")):
                continue
            ident = str(server.get("id") or server.get("name") or "").strip()
            if not ident or ident in seen:
                continue
            seen.add(ident)
            spec = dict(server)
            spec.update(name=ident, kind="mcp")
            providers.append(cls.from_provider_spec(spec))
        return providers

    def has_tools(self) -> bool:
        return self._client is not None

    def invalidate(self) -> None:
        drop = getattr(self._client, "invalidate_list_cache", None)
        if callable(drop):
            drop()

    def _list_user(self, ctx: Any) -> str:
        return str(getattr(ctx, "user", "") or "")

    def _list_agent_id(self, ctx: Any) -> str:
        return str(getattr(ctx, "agent_id", "") or "")

    def _list_coro(self, ctx: Any):
        return self._client.list_tools(user=self._list_user(ctx), agent_id=self._list_agent_id(ctx))

    def close(self) -> None:
        """Close the held MCP session (and a stdio server process). Idempotent."""
        try:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()
        finally:
            from mas.runtime.layers.lifecycle import call_stop

            call_stop(self.inner)

    def _run(self, coro: Any) -> Any:
        runner = getattr(self._client, "run", None)
        if callable(runner):
            return runner(coro)
        return run_sync(coro)

    def discover_tools(self, *, ctx: Any = None) -> List[Dict[str, Any]]:
        """MCP ``tools/list`` advertisement. Called at runtime init for ``*`` claims."""
        try:
            tools = self._run(self._list_coro(ctx))
            return [as_mas_tool_spec(item) for item in (tools or []) if isinstance(item, dict)]
        except Exception as exc:
            logger.error("Failed to list tools from MCP client: %s", mcp_error_text(exc))
            raise

    def list_tools(self, *, ctx: Any = None) -> List[Dict[str, Any]]:
        """Advertise claimed names. Explicit lists skip ``tools/list``."""
        if self.tools_claim != "*":
            return [{"name": n, "parameters": {"type": "object", "properties": {}}} for n in self.tools_claim]
        return self.discover_tools(ctx=ctx)

    async def _alist(self, ctx: Any = None) -> list[dict[str, Any]]:
        """``tools/list`` on the caller's loop (the session stays on the client's own)."""
        call = self._list_coro(ctx)
        arun = getattr(self._client, "arun", None)
        return (await arun(call) if callable(arun) else await call) or []

    async def listing(self) -> tuple[str, ...]:
        """The tool names this server serves: the claim when it names them (no call), else its ``tools/list``.

        A failure is a :class:`ClassifiedFailure` (``sent`` False when the server was never reached)."""
        if self.tools_claim != "*":
            return tuple(self.tools_claim)
        try:
            tools = await self._alist()
        except Exception as exc:
            logger.error("Failed to list tools from MCP client: %s", mcp_error_text(exc))
            raise self._typed(exc) from None
        return tuple(dict.fromkeys(str(t["name"]) for t in tools if isinstance(t, dict) and t.get("name")))

    async def probe(self) -> Probe:
        """Whether the server answers a fresh ``tools/list`` (the list cache is dropped first). Never raises."""

        async def check() -> None:
            self.invalidate()
            await self._alist()

        return await timed_probe(check)

    @staticmethod
    def _typed(exc: BaseException) -> ClassifiedFailure:
        """*exc* as the typed failure of a call: a layer's refusal ran nothing (``sent`` False, fatal), anything else
        is classified by what the transport raised."""
        if isinstance(exc, LayerRefusal):
            failure = ClassifiedFailure(str(exc), failure_class=FailureClass.FATAL, code="REFUSED")
            failure.sent = False
            return failure
        return typed_failure(exc, message=f"MCP request failed: {mcp_error_text(exc)}")

    async def acall_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        ctx: Any = None,
        user: str = "",
        **kwargs: Any,
    ) -> Any:
        if self.tools_claim != "*" and tool_name not in self.tools_claim:
            return {
                "is_error": True,
                "content": f"[mcp] tool {tool_name!r} is not advertised",
                "tool": tool_name,
            }
        options = dict(kwargs)
        if self.timeout is not None:
            options.setdefault("timeout_seconds", self.timeout)
        try:
            call = self._client.call_tool(tool_name, arguments, **options)
            arun = getattr(self._client, "arun", None)
            result = await arun(call) if callable(arun) else await call
            mapped = as_mas_tool_result(result)
            if mapped.get("is_error"):
                mapped.setdefault("tool", tool_name)
            return mapped
        except LayerRefusal as exc:
            # a layer's refusal is a value-free code: it is the whole story, with no traceback
            logger.error("MCP tool %s refused: %s", tool_name, exc)
            if self.typed_errors or typed_requested():
                raise self._typed(exc) from None
            return translate_mcp_error(exc)
        except Exception as exc:
            logger.error("Error calling MCP tool %s: %s", safe_text(tool_name), mcp_error_text(exc))
            if self.typed_errors or typed_requested():
                raise self._typed(exc) from None
            return translate_mcp_error(exc)
