#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Engine tool loop — delegation plugin and manifest tool provider dispatch."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mas.runtime.aio import run_sync, warn_sync_plugin
from mas.runtime.engine.manifest_tool_provider import ManifestToolLoadError
from mas.runtime.engine.tool_routing import ExplicitToolUnavailableError, UnclaimedToolError

if TYPE_CHECKING:
    from mas.runtime.boundary.delegation.protocol import DelegationContract
    from mas.runtime.boundary.engine_tools import EngineToolContract
    from mas.runtime.engine.manifest_tool_provider import ManifestToolProvider


@dataclass(frozen=True)
class InFlightTool:
    """The tool call one engine is dispatching, so layers around it can name its target.

    ``owner`` is the dispatching engine (``id(engine)``): an engine run by a tool (a delegated child)
    sets its own and never reads its parent's.
    """

    owner: int
    name: str
    arguments: dict[str, Any]
    #: The kernel's correlation id of this call (the one its governance decision and its tool records carry).
    call: int = 0


IN_FLIGHT_TOOL: contextvars.ContextVar[InFlightTool | None] = contextvars.ContextVar(
    "mas_engine_tool_call",
    default=None,
)


class ToolExecutionError(RuntimeError):
    """Raised when a tool cannot be executed."""


class _DelegationEngineTool:
    """Adapt the existing DelegationContract to the ordered engine-tool seam."""

    def __init__(self, delegation: DelegationContract) -> None:
        self.delegation = delegation

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool:
        offers = getattr(self.delegation, "offers", None)
        if callable(offers):
            return bool(offers(tool_name))
        return self.delegation.is_delegate_tool(tool_name)

    async def acall(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ctx: Any = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str:
        acall = getattr(self.delegation, "acall_delegate_tool", None)
        if callable(acall):
            return await acall(
                tool_name, arguments, correlation_id=correlation_id, caller_call_id=caller_call_id, ctx=ctx
            )
        warn_sync_plugin(self.delegation, "call_delegate_tool", "acall_delegate_tool")
        return await run_sync(
            self.delegation.call_delegate_tool,
            tool_name,
            arguments,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
        )


def format_tool_result(result: Any, *, ctx: Any = None, call_id: str = "", media_store: Any = None) -> str:
    """Format tool result as string for LLM consumption.

    A ``chunk`` key on a dict result is generic archive metadata — it is
    stashed on ``ctx`` and omitted from the model-facing JSON. A ``media`` key
    is moved into the media store and stashed the same way (see ``tool_media``).
    """
    from mas.runtime.boundary.context.chunk_meta import pop_tool_chunk, stash_pending_chunk_meta
    from mas.runtime.boundary.context.tool_media import pop_tool_media, stash_pending_tool_media

    result, media = pop_tool_media(result, media_store)
    if ctx is not None and media:
        stash_pending_tool_media(ctx, call_id, media)
    payload, meta = pop_tool_chunk(result)
    if ctx is not None and meta:
        stash_pending_chunk_meta(ctx, call_id, meta)
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        return json.dumps(payload, indent=2, default=str)
    return str(payload)


def _sandbox_for(ctx: Any, sandbox: Any) -> Any:
    if sandbox is not None:
        return sandbox
    if ctx is not None:
        found = getattr(ctx, "execute_sandbox", None)
        if found is not None:
            return found
    from mas.runtime.boundary.sandbox import PassthroughSandbox

    return PassthroughSandbox()


def tool_is_idempotent(tool: str, spec: dict[str, Any] | None) -> bool:
    """True when *spec* declares tool *tool* ``idempotent``. A tool the spec does not list is not."""
    tools = (spec or {}).get("tools") if isinstance(spec, dict) else None
    if not isinstance(tools, list):
        return False
    for item in tools:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("id") or "")
        if name != tool:
            continue
        inner = item.get("spec") if isinstance(item.get("spec"), dict) else item
        return bool(inner.get("idempotent"))
    return False


def _tool_timeout(
    provider: Any, tool: str, ctx: Any, engine_s: float | None, *, honour_hints: bool = False
) -> float | None:
    """The seconds one call of *tool* may take. By default only the deployment's ``engine.timeout``.

    With ``honour_hints`` (``engine.enforce_tool_timeouts``) the smaller of that and the tool's own
    ``timeout_seconds`` (its ``kind: Tool`` manifest or ``get_timeout_seconds()`` hint). Those hints
    were only advertised before, so they are not enforced unless the deployment asks. ``None`` is no limit."""
    own = None
    lookup = getattr(provider, "tool_timeout_s", None) if honour_hints else None
    if callable(lookup):
        own = lookup(tool, ctx=ctx)
    bounds = [float(b) for b in (own, engine_s) if b is not None and b > 0]
    return min(bounds) if bounds else None


async def _acall_provider(
    provider: Any,
    tool: str,
    arguments: dict[str, Any] | None,
    *,
    ctx: Any,
    user: str,
    caller_call_id: str,
    media_store: Any = None,
    timeout_s: float | None = None,
    honour_tool_timeouts: bool = False,
) -> str:
    from mas.runtime.contracts.tool_contract import invoke_call_tool

    async def _run() -> Any:
        acall_tool = getattr(provider, "acall_tool", None)
        if callable(acall_tool):
            from mas.runtime.engine.tool_workers import provider_ctx

            result = acall_tool(tool, arguments or {}, ctx=provider_ctx(provider, ctx), user=user)
            if inspect.isawaitable(result):
                result = await result
            return result
        from mas.runtime.engine.tool_workers import arun_sync_tool

        return await arun_sync_tool(
            invoke_call_tool,
            provider.call_tool,
            tool,
            arguments or {},
            owner=provider,
            ctx=ctx,
            user=user,
        )

    bound = _tool_timeout(provider, tool, ctx, timeout_s, honour_hints=honour_tool_timeouts)
    try:
        if bound is None:
            result = await _run()
        else:
            deadline = asyncio.timeout(bound)
            try:
                async with deadline:
                    result = await _run()
            except TimeoutError:
                if not deadline.expired():
                    raise  # the tool raised it: its own error, not the engine's deadline
                # The call is cancelled. A sync tool running in a worker thread cannot be stopped: its
                # thread finishes alone and its result is dropped. The call's tool_concurrency slot is free at once, so
                # the bound counts calls the engine waits for, not threads still running.
                from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass

                raise ClassifiedFailure(
                    f"tool {tool!r} timed out after {bound:g} s",
                    failure_class=FailureClass.TRANSIENT,
                    code="TOOL_TIMEOUT",
                ) from None
    except (ManifestToolLoadError, UnclaimedToolError, ExplicitToolUnavailableError) as exc:
        raise ToolExecutionError(str(exc)) from exc
    return format_tool_result(result, ctx=ctx, call_id=caller_call_id, media_store=media_store)


async def aexecute_engine_tool(
    tool: str,
    *,
    delegation: DelegationContract | None = None,
    engine_contracts: tuple[EngineToolContract, ...] | list[EngineToolContract] = (),
    ctx: Any = None,
    user: str = "",
    arguments: dict[str, Any] | None = None,
    tool_provider: ManifestToolProvider | None = None,
    correlation_id: int = 0,
    caller_call_id: str = "",
    sandbox: Any = None,
    placement: Any | None = None,
    media_store: Any = None,
    timeout_s: float | None = None,
    honour_tool_timeouts: bool = False,
) -> str:
    """Async twin of :func:`execute_engine_tool`.

    Routes to ``acall`` / ``adelegate`` / ``aspawn`` when present so nested
    agent turns can overlap. Plugin tools use ``acall_tool``. An async
    ``on_execute_tool`` (or ``execute``) is awaited on the loop;
    ``on_aexecute_tool`` still wins when present. A sync method runs where the
    deployment says (``tool_workers``: inline or thread). The tool sees the same
    sealed context either way. ExecuteSandbox wraps the body after ALLOW; it is
    not a new envelope symbol. Retry is a layer around this invoke, not a loop
    in the engine. ``timeout_s`` (RuntimeEngine ``engine.timeout``) bounds a provider tool call;
    with ``honour_tool_timeouts`` (``engine.enforce_tool_timeouts``) the tool's own ``timeout_seconds``
    bounds it too, the smaller winning. Past the bound the call is cancelled and answered with a
    ``TOOL_TIMEOUT`` failure; a ``TimeoutError`` the tool raises itself is its own error. Delegations
    and system-plugin tools are not bounded. A sync tool cancelled this way keeps its worker thread until it
    returns on its own (a thread cannot be stopped), but its ``tool_concurrency`` slot is free at once: the
    bound counts the calls awaited, so a tool that outlives its timeout runs beside the next ones.
    """
    from mas.runtime.reliability.classes import ClassifiedFailure
    from mas.runtime.reliability.classify import classify_tool_exception

    box = _sandbox_for(ctx, sandbox)
    if placement is not None:
        from mas.runtime.engine.tool_workers import bind_placement, unbind_placement

        token = bind_placement(placement)
        try:
            return await aexecute_engine_tool(
                tool,
                delegation=delegation,
                engine_contracts=engine_contracts,
                ctx=ctx,
                user=user,
                arguments=arguments,
                tool_provider=tool_provider,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                sandbox=sandbox,
                media_store=media_store,
                timeout_s=timeout_s,
                honour_tool_timeouts=honour_tool_timeouts,
            )
        finally:
            unbind_placement(token)

    async def _body() -> str:
        contracts = list(engine_contracts)
        if delegation is not None:
            contracts.insert(0, _DelegationEngineTool(delegation))
        for contract in contracts:
            if contract.claims(tool, ctx=ctx):
                call = getattr(contract, "acall", None)
                if callable(call):
                    result = await call(
                        tool,
                        arguments or {},
                        ctx=ctx,
                        correlation_id=correlation_id,
                        caller_call_id=caller_call_id,
                    )
                else:
                    warn_sync_plugin(contract, "call", "acall")
                    result = await run_sync(
                        contract.call,
                        tool,
                        arguments or {},
                        ctx=ctx,
                        correlation_id=correlation_id,
                        caller_call_id=caller_call_id,
                    )
                return format_tool_result(
                    "" if result is None else result, ctx=ctx, call_id=caller_call_id, media_store=media_store
                )
        if tool_provider is None:
            raise ToolExecutionError(f"No manifest tool provider configured; cannot execute {tool!r}")
        return await _acall_provider(
            tool_provider,
            tool,
            arguments,
            ctx=ctx,
            user=user,
            caller_call_id=caller_call_id,
            media_store=media_store,
            timeout_s=timeout_s,
            honour_tool_timeouts=honour_tool_timeouts,
        )

    try:
        return await box.arun(_body, tool_name=tool)
    except ClassifiedFailure:
        raise
    except Exception as exc:
        failure = classify_tool_exception(exc)
    # Raised outside the handler: the tool's exception (an SDK body, a URL query) is neither cause nor context.
    raise failure
