#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Live LLM engine — EngineContract over an LLMProvider plugin."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from mas.library.standard.lib.comm.send_routes import LAST_SEND_ROUTE
from mas.library.standard.lib.llm.output_limits import (
    OutputLimits,
    resolve_output_limits,
    sum_usage,
)
from mas.library.standard.lib.llm.reasoning import (
    ReasoningSettings,
    ReasoningStream,
    coerce_reasoning_settings,
    reasoning_settings_from_manifest,
    reasoning_text,
    think_block_text,
)
from mas.library.standard.lib.llm.request import (
    SamplingSettings,
    extra_from_manifest,
    model_entry_from_manifest,
    sampling_settings_from_manifest,
)
from mas.library.standard.lib.llm.textual_tool_calls import (
    maybe_recover_textual_tool_calls,
    repair_merged_arg_keys,
    tool_call_recovery_from_spec,
)
from mas.library.standard.lib.llm.tool_definitions import openai_tools
from mas.runtime.contracts.content_types import estimate_prompt_tokens, estimate_tool_tokens
from mas.runtime.contracts.context_assembly import assemble_llm_messages
from mas.runtime.contracts.engine import CallDescription, describe_call
from mas.runtime.contracts.llm_provider import DEFAULT_TEMPERATURE
from mas.runtime.contracts.session_handles import ids_of
from mas.runtime.driver.executors.tool import ToolExecutionError
from mas.runtime.driver.obs_tap import ExchangeSnapshot, format_exchange_snapshot, tool_def_names
from mas.runtime.driver.run_seed import current_run_seed
from mas.runtime.layers.call import CALL, Call, announce, llm_payload, tool_call, tool_call_of
from mas.runtime.layers.lifecycle import Lifecycle, acall_tick
from mas.runtime.layers.probe import PeerProber, ToolProber
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.classify import (
    classify_llm_failure,
    classify_llm_http_error,
    context_overflow_input_tokens,
    is_context_overflow,
)
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

if TYPE_CHECKING:
    from mas.runtime.contracts.context_host import ContextHost

logger = logging.getLogger(__name__)

# The reasoning interval of the LLM call in progress (see LiveLlmEngine._reasoning_for).
_REASONING_STREAM: contextvars.ContextVar[ReasoningStream | None] = contextvars.ContextVar(
    "mas_llm_reasoning_stream", default=None
)


# The LLM_CALL the engine is answering, for the exchange stack (it is built below the message assembly).
_LLM_IO: contextvars.ContextVar[InvokeEngineIo | None] = contextvars.ContextVar("mas_llm_io", default=None)


class TruncatedCompletionError(RuntimeError):
    """Raised when ``on_truncation: error`` and the completion hit its token budget."""


@dataclass
class _InfraDispatchPort(ToolProber, PeerProber):
    """Innermost LLM/tool body for infra steps. Listed members only; not a public engine."""

    owns_call_identity: ClassVar[bool] = True
    engine: LiveLlmEngine

    async def aprobe_tool(self, name: str, arguments: Mapping[str, Any]) -> None:
        await self.engine.aprobe_tool(name, arguments)

    async def aprobe_peer(self, name: str) -> bool | None:
        return await self.engine.aprobe_peer(name)

    def tool_hook(self, tool_name: str, hook: str) -> Any | None:
        """An optional hook of a tool (``cache_key``, ``may_cache_result``), or ``None``."""
        lookup = getattr(self.engine.tool_provider, "tool_hook", None)
        return lookup(tool_name, hook, ctx=self.engine.ctx) if callable(lookup) else None

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        return await self.engine._adispatch(io)

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return await self.engine.aexchange_preview(op, correlation_id=correlation_id)

    @property
    def model(self) -> str:
        return self.engine.model

    @property
    def api_base(self) -> str:
        return self.engine.api_base

    @property
    def llm_proxy(self) -> dict[str, Any] | None:
        return self.engine.llm_proxy

    @property
    def llm_proxies(self) -> dict[str, dict[str, Any]] | None:
        return self.engine.llm_proxies

    @property
    def ctx(self) -> ContextHost | None:
        return self.engine.ctx


@dataclass
class _LlmExchangePort:
    """The body of the exchange stack: the one provider exchange of an LLM call, below the message assembly.

    It owns the identity of the call for the layers above it. It has no endpoint of its own (the route does), so a
    layer that keeps state per target keeps it under the logical name ``llm:<model>``.
    """

    owns_call_identity: ClassVar[bool] = True
    engine: LiveLlmEngine

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        return await self.engine._aexchange(io)

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return await self.engine.aexchange_preview(op, correlation_id=correlation_id)

    @property
    def model(self) -> str:
        payload = llm_payload() or {}
        return str(payload.get("model") or self.engine.model)

    @property
    def api_base(self) -> str:
        return ""

    @property
    def llm_proxy(self) -> dict[str, Any] | None:
        return self.engine.llm_proxy

    @property
    def llm_proxies(self) -> dict[str, dict[str, Any]] | None:
        return self.engine.llm_proxies

    @property
    def ctx(self) -> ContextHost | None:
        return self.engine.ctx


@dataclass
class _ToolDestRouter:
    """Pick the dest wrap for the server that claims this tool, else dispatch.

    The owners of the tool names are built once from the servers' claims and swapped when the registry builds another
    table; a call only reads them. By default a call goes to the best route of its name. With a ``fallback`` layer
    above (``fall_back``) the call goes through a route stage instead: a failed route is skipped and the next route of
    the name runs, within what the fallback layer allows (never a second route for a tool that may not repeat, once its
    request left).
    """

    engine: LiveLlmEngine
    destinations: dict[str, Any]
    servers: dict[str, dict[str, Any]]
    fallback: Any
    fall_back: bool = False
    _owners: Any = field(default=None, init=False, repr=False)
    _owners_key: Any = field(default=None, init=False, repr=False)
    _stage: Any = field(default=None, init=False, repr=False)

    # The router answers for the identity of the call below it only when a fallback layer is above (it reads the spec to
    # tell an idempotent tool); otherwise the layers above see what they always saw.
    owns_call_identity: ClassVar[bool] = True
    model = ""
    api_base = ""

    @property
    def ctx(self) -> ContextHost | None:
        return self.engine.ctx if self.fall_back else None

    def _pending_name(self, correlation_id: int) -> str:
        in_flight = self.engine._in_flight()
        if in_flight is not None:
            return in_flight.name
        by_cid = self.engine._pending_tools_by_cid.get(correlation_id)
        if by_cid is not None:
            return str(by_cid[0] or "")
        return str(self.engine._pending_tool or "")

    def _advertised_by_server(self) -> dict[str, tuple[str, ...]]:
        from mas.runtime.registry.tool_routes import SYSTEM_TOOL_NAMES

        provider = self.engine.tool_provider
        raw = provider.advertised_names_by_provider() if provider is not None else {}
        buckets: dict[str, tuple[str, ...]] = {}
        for sid, names in raw.items():
            token = str(sid or "").strip()
            kept = tuple(
                name for name in (str(item).strip() for item in names or ()) if name and name not in SYSTEM_TOOL_NAMES
            )
            if token and kept:
                buckets[token] = kept
        return buckets

    def owners(self) -> Any:
        """The owners of the tool names. Rebuilt (and the reference swapped) only when the registry's table changed."""
        from mas.runtime.registry.tool_routes import ToolOwners, tool_server_claim

        provider = self.engine.tool_provider
        generation = getattr(provider, "generation", None)
        advertised = self._advertised_by_server()
        key = (generation, tuple(sorted(advertised.items())))
        if self._owners is None or key != self._owners_key:
            claims = []
            for sid, server in self.servers.items():
                payload = dict(server or {})
                extra = advertised.get(sid)
                if extra and not payload.get("advertised"):
                    payload["advertised"] = extra
                claims.append(tool_server_claim(sid, payload))
            self._owners, self._owners_key = ToolOwners(claims), key
        return self._owners

    def _owner(self, tool: str) -> str | None:
        return self.owners().owner(tool)

    def _pick(self, correlation_id: int) -> Any:
        sid = self._owner(self._pending_name(correlation_id))
        if sid is not None:
            wrap = self.destinations.get(sid)
            if wrap is not None:
                return wrap
        return self.fallback

    def _leaf(self, sid: str) -> Any:
        return _ToolRouteLeaf(self, sid)

    def _route_stage(self) -> Any:
        if self._stage is None:
            from mas.runtime.layers.route_stage import RouteStage

            class _Leaves(dict):
                def __missing__(leaves, key: tuple[str, str]) -> Any:  # noqa: N805
                    leaves[key] = self._leaf(key[1])
                    return leaves[key]

            self._stage = RouteStage(lambda: self.owners().index, _Leaves())
        return self._stage

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if self.fall_back:
            call = CALL.get()
            name = self._pending_name(io.correlation_id)
            if call is not None and call.target.startswith("tool:") and self.owners().routes(name):
                return await self._route_stage().ainvoke(io)
        sid = self._owner(self._pending_name(io.correlation_id))
        return self._stamped(await self._pick(io.correlation_id).ainvoke(io), sid)

    def _stamped(self, ret: EngineIoReturn, sid: str | None) -> EngineIoReturn:
        """Say which route ran the call and the version of the table that chose it, so a replay can check the choice."""
        if sid is None:
            return ret
        stamp = {"layer": "route", "route": sid, "version": self.owners().version}
        return ret.model_copy(update={"cache_events": [*ret.cache_events, stamp]})

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        return str(await self._pick(correlation_id).aexchange_preview(op, correlation_id=correlation_id) or "")


class _ToolRouteLeaf:
    """The stack of one route of a tool: the call, told which route it is on, through that server's wrap."""

    def __init__(self, router: _ToolDestRouter, sid: str) -> None:
        self.router, self.sid = router, sid

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        from mas.runtime.layers.call import announce, with_meta

        call = CALL.get()
        token = announce(with_meta(call, route=self.sid)) if call is not None else None
        try:
            target = self.router.destinations.get(self.sid) or self.router.fallback
            return self.router._stamped(await target.ainvoke(io), self.sid)
        finally:
            if token is not None:
                CALL.reset(token)

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        target = self.router.destinations.get(self.sid) or self.router.fallback
        return str(await target.aexchange_preview(op, correlation_id=correlation_id) or "")


@dataclass
class LiveLlmEngine(Lifecycle):
    """The ``live`` engine: delegates chat completions to LLMProvider plugins and runs the tools of a tool provider."""

    capabilities: ClassVar[frozenset[str]] = frozenset({"llm", "tools", "summarize", "stream", "budget", "interrupt"})

    ctx: ContextHost | None = None
    manifest: dict | None = None
    # The spec-log content hash the model settings were last resolved at (see ``_refresh_live_settings``).
    _settings_hash: str | None = field(default=None, init=False, repr=False)
    _explicit: frozenset[str] = field(default=frozenset(), init=False, repr=False)
    _max_tokens_arg: int | None = field(default=None, init=False, repr=False)
    api_base: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    # None takes the model row's temperature, then the catalog default.
    temperature: float | None = None
    # None sends no limit (server default). Reasoning models bill thinking
    # against the same budget, see llm_output_limits.
    max_tokens: int | None = None
    output_limits: OutputLimits | None = None
    reasoning_effort: str | None = None
    reasoning: ReasoningSettings | dict[str, Any] | None = None
    extra_body: dict[str, Any] | None = None
    cache_path: Path | None = None
    use_cache: bool = True
    cache_read: bool = True
    cache_write: bool = True
    stream: bool = False
    use_tool_loop: bool = False
    # Textual tool-call heuristics turned on; None reads spec.models[].tool_call_recovery (off by default).
    tool_call_recovery: frozenset[str] | None = None
    tool_placement: Any | None = None  # ToolPlacement from the RuntimeEngine; None = defaults
    tool_timeout_s: float | None = None  # RuntimeEngine ``engine.timeout``: seconds one provider tool call may take
    enforce_tool_timeouts: bool = False  # engine.enforce_tool_timeouts: also honour each tool's own timeout_seconds
    llm_proxy: dict[str, Any] | None = None
    llm_proxies: dict[str, dict[str, Any]] | None = None
    http_timeout: float | None = None
    manifest_dir: Path | None = None
    delegation: Any | None = None
    engine_tool_contracts: tuple[Any, ...] = ()
    delegation_peer_descriptions: dict[str, str] | None = None
    tool_provider: Any | None = None
    # Where bytes of media a tool returns are written (the host's store; None refuses tool media).
    media_store: Any | None = None
    llm_provider: Any | None = None
    kernel_config: Any | None = field(default=None, repr=False)
    _pending_tool: str = field(default="", init=False)
    _pending_tool_args: dict[str, Any] = field(default_factory=dict, init=False)
    _pending_tools_by_cid: dict[int, tuple[str, dict[str, Any]]] = field(default_factory=dict, init=False)
    _offered_tool_names: list[str] = field(default_factory=list, init=False)
    _refused: dict[int, EngineIoReturn] = field(default_factory=dict, init=False, repr=False)
    _model_access: Any | None = field(default=None, init=False)
    _infra_stack: Any = field(default=None, init=False, repr=False)
    #: The shared layers that observe failures or fall back to another route (a breaker, the fallback layer) wrap the
    #: provider exchange, below the message assembly: a provider failure is raised through them and becomes the ERROR
    #: return above the exchange. ``None`` when no shared layer does.
    _exchange_stack: Any = field(default=None, init=False, repr=False)
    _tool_stack: Any = field(default=None, init=False, repr=False)
    _tool_destinations: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    def set_scheduled_tool(self, name: str, arguments: dict[str, Any] | None = None) -> None:
        """Kernel-scheduled tool (e.g. plan-execute)."""
        self._pending_tool = name
        self._pending_tool_args = dict(arguments or {})

    def _refresh_live_settings(self) -> None:
        """Take the model settings from the running spec when it has changed since the last call.

        The session's spec log gives each revision a content hash. The engine remembers the hash it last read and
        compares it on each call (no copy of the spec unless it moved), then resolves every model setting again
        from the whole spec at that revision, so a call sees the spec before a change or after it, never half of one.
        """
        ctx = self.ctx
        log = getattr(ctx, "spec_log", None) or getattr(getattr(ctx, "managed_session", None), "spec_log", None)
        session_id = ids_of(ctx)[0]
        if log is None or not session_id:
            return
        head = log.latest(str(session_id))
        if head is None or head.content_hash == self._settings_hash:
            return
        first = self._settings_hash is None
        self._settings_hash = head.content_hash
        if first and head.revision == 0:
            return  # the spec this engine was built from
        live = {**(self.manifest or {}), "spec": log.current_spec(str(session_id))}
        self._resolve_model_settings(live)

    def _resolve_model_settings(self, manifest: dict | None) -> None:
        """Resolve every setting the model row gives from ``manifest``, except those the constructor fixed."""
        explicit = self._explicit
        if "reasoning" not in explicit:
            self.reasoning = coerce_reasoning_settings(reasoning_settings_from_manifest(manifest, model=self.model))
            self.reasoning_effort = self.reasoning.effort
        sampling = sampling_settings_from_manifest(manifest, model=self.model)
        if (seed := current_run_seed()) is not None:  # the run's seed wins over a model's own
            sampling = SamplingSettings({**sampling.values, "seed": seed})
        self.sampling = sampling
        if "temperature" not in explicit:
            value = sampling.values.get("temperature")
            self.temperature = float(value) if value is not None else DEFAULT_TEMPERATURE
        if "output_limits" not in explicit:
            self.output_limits = resolve_output_limits(
                manifest,
                model=self.model,
                generation=(self.llm_proxy or {}).get("generation"),
                max_tokens_override=self._max_tokens_arg,
            )
            self.max_tokens = self.output_limits.max_tokens
        if "extra_body" not in explicit:
            self.extra_body = extra_from_manifest(manifest, model=self.model)
        if "tool_call_recovery" not in explicit:
            entry = model_entry_from_manifest(manifest, model=self.model) or {}
            self.tool_call_recovery = tool_call_recovery_from_spec(entry.get("tool_call_recovery"))

    def set_tool_for_correlation(self, correlation_id: int, name: str, arguments: dict[str, Any] | None = None) -> None:
        self._pending_tools_by_cid[correlation_id] = (name, dict(arguments or {}))

    def __post_init__(self) -> None:
        # Resolve model name recursively through infra manifest mappings
        # (e.g., default -> haiku -> bedrock/anthropic.claude-haiku-...)
        infra_spec = (self.llm_proxy or {}).get("spec") or {}
        from mas.library.standard.lib.llm.catalog import resolve_model_recursive

        self.model = resolve_model_recursive(self.model, infra_spec) or self.model

        self._max_tokens_arg = self.max_tokens
        self._explicit = frozenset(
            name
            for name, given in (
                ("reasoning", self.reasoning is not None or self.reasoning_effort is not None),
                ("temperature", self.temperature is not None),
                ("output_limits", self.output_limits is not None),
                ("extra_body", self.extra_body is not None),
                ("tool_call_recovery", self.tool_call_recovery is not None),
            )
            if given
        )
        if "reasoning" in self._explicit:
            self.reasoning = coerce_reasoning_settings(self.reasoning, effort=self.reasoning_effort)
            self.reasoning_effort = self.reasoning.effort
        self._resolve_model_settings(self.manifest)
        spec = ((self.manifest or {}).get("spec") or {}) if isinstance(self.manifest, dict) else {}
        if self.llm_provider is None:
            self.llm_provider = self._default_llm_provider()
        self.llm_provider = self._wrap_cache(self.llm_provider)
        # Tests that still inspect _model_access see the routed provider.
        self._model_access = self.llm_provider
        from mas.runtime.layers.control import resolve_call_pipeline

        self.install_tool_pipeline(resolve_call_pipeline(spec, [], kind="tool"))

    def install_infra_pipeline(self, pipeline: list[dict[str, Any]] | None) -> None:
        """Wrap this engine's LLM call with ``per: all`` steps only.

        Destination steps (scheduler, fault) wrap each leaf. Passing one
        here is an error; split the pipeline first.
        """
        from mas.runtime.layers.compose import falls_back, observes_failures, order_steps, require_order
        from mas.runtime.layers.pipeline import (
            middleware_id,
            split_pipeline_layers,
            wrap_call_stack,
        )

        steps = [dict(step) for step in (pipeline or []) if isinstance(step, dict)]
        common, per_leaf = split_pipeline_layers(steps)
        if per_leaf:
            names = [middleware_id(step) or "?" for step in per_leaf]
            raise ValueError(
                f"install_infra_pipeline only accepts per: all steps; got destination {names}. Wrap those on each leaf."
            )
        # From the first layer that reacts to a failure (a breaker, retry) or moves on to another route (the fallback)
        # down, the layers wrap the provider exchange itself: the assembly of the messages is not repeated by a retry
        # or a fallback, and the failure reaches them as the exception it is. Those above it (the response cache)
        # wrap the whole call, as before.
        ordered = order_steps(common)
        require_order(ordered)
        cut = next((i for i, step in enumerate(ordered) if observes_failures(step) or falls_back(step)), len(ordered))
        outer, inner = ordered[:cut], ordered[cut:]
        self._infra_stack = wrap_call_stack(_InfraDispatchPort(self), outer) if outer else None
        self._exchange_stack = wrap_call_stack(_LlmExchangePort(self), inner) if inner else None

    def install_tool_pipeline(
        self,
        pipeline: list[dict[str, Any]] | None,
        *,
        destinations: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Wrap this engine's tool call with ``per: all`` ``for: tool`` steps.

        Destination tool steps wrap each tool server via ``PipedToolCall``.
        Passing a destination step in *pipeline* is an error; put those
        on *destinations* instead.
        """
        from mas.runtime.layers.compose import falls_back
        from mas.runtime.layers.pipeline import (
            filter_pipeline_for_kind,
            layer_role,
            middleware_id,
            split_pipeline_layers,
            wrap_call_stack,
            wrap_tool_pipeline,
        )

        steps = filter_pipeline_for_kind(
            [dict(step) for step in (pipeline or []) if isinstance(step, dict)],
            "tool",
        )
        common, per_dest = split_pipeline_layers(steps)
        if per_dest:
            names = [middleware_id(step) or "?" for step in per_dest]
            raise ValueError(
                "install_tool_pipeline only accepts per: all steps; "
                f"got destination {names}. Wrap those on each tool server."
            )
        dispatch = _InfraDispatchPort(self)
        dest_wraps: dict[str, Any] = {}
        dest_servers = {str(name): dict(server or {}) for name, server in (destinations or {}).items()}
        for name, server in dest_servers.items():
            dest_steps = filter_pipeline_for_kind(
                [dict(step) for step in server.get("pipeline") or [] if isinstance(step, dict)],
                "tool",
            )
            _, dest_only = split_pipeline_layers(dest_steps)
            # The tool provider built its own transport and protocol layers; only wrap steps go around it.
            dest_only = [step for step in dest_only if layer_role(step) == "wrap"]
            if dest_only:
                dest_wraps[name] = wrap_tool_pipeline(dispatch, dest_only)
        self._tool_destinations = dest_wraps
        inner: Any = (
            _ToolDestRouter(
                engine=self,
                destinations=dest_wraps,
                servers=dest_servers,
                fallback=dispatch,
                fall_back=any(falls_back(step) for step in common),
            )
            if dest_wraps
            else dispatch
        )
        if not common and not dest_wraps:
            self._tool_stack = None
            return
        if not common:
            self._tool_stack = inner
            return
        self._tool_stack = wrap_call_stack(inner, common)

    async def atick(self) -> None:
        """Periodic work of the tool layers; run before each LLM call."""
        await acall_tick(self._tool_stack)
        for wrap in self._tool_destinations.values():
            await acall_tick(wrap)

    async def aprobe_peer(self, name: str) -> bool | None:
        """Check a peer through the delegation's link. Not a model call: no budget, no layers."""
        probe = getattr(self.delegation, "aprobe", None)
        if not callable(probe):
            return None
        return await probe(name, ctx=self.ctx)

    async def aprobe_tool(self, name: str, arguments: Mapping[str, Any]) -> None:
        """Run a tool the running spec took away, to see whether it is back. Not a model call: no budget, no layers."""
        if self.tool_provider is None:
            raise ToolExecutionError(f"no tool provider to probe {name!r}")
        from mas.runtime.contracts.session_handles import current_spec_for_advertise
        from mas.runtime.driver.executors.tool import tool_is_idempotent

        if not tool_is_idempotent(name, current_spec_for_advertise(self.ctx)):
            # A probe runs outside the model's turn; only a tool declared safe to repeat may be called that way.
            raise ToolExecutionError(f"tool {name!r} is not declared idempotent, so it cannot be a probe")
        await self.tool_provider.aprobe_tool(name, dict(arguments), ctx=self.ctx)

    def stop(self) -> None:
        from mas.runtime.layers.lifecycle import call_stop

        call_stop(self._tool_stack)
        call_stop(self._infra_stack)
        call_stop(self.llm_provider)
        call_stop(self.tool_provider)
        closer = getattr(self.tool_provider, "close", None)
        if callable(closer):
            closer()
        for wrap in self._tool_destinations.values():
            call_stop(wrap)

    def _default_llm_provider(self) -> Any:
        from mas.library.standard.lib.llm.providers import llm_provider_from_infra

        proxy = dict(self.llm_proxy or {})
        proxy.setdefault("api_base", self.api_base)
        if self.http_timeout is not None:
            proxy.setdefault("timeout", self.http_timeout)
        return llm_provider_from_infra(
            proxy,
            manifest=self.manifest,
            stream=self.stream,
            reasoning_effort=self.reasoning.effort,
            reasoning=self.reasoning.to_spec_dict(),
        )

    def _wrap_cache(self, provider: Any) -> Any:
        if not (self.use_cache and (self.cache_read or self.cache_write) and self.cache_path):
            return provider
        from mas.library.standard.lib.llm.providers import wrap_llm_provider_cache

        return wrap_llm_provider_cache(
            provider,
            cache_path=self.cache_path,
            cache_read=self.cache_read,
            cache_write=self.cache_write,
        )

    def reset_turn_state(self) -> None:
        self._pending_tool = ""
        self._pending_tool_args = {}
        self._pending_tools_by_cid.clear()
        self._offered_tool_names = []

    def _admit(self, io: InvokeEngineIo) -> EngineIoReturn | None:
        """The one budget stage: the ERROR return of a call over a ceiling (spec.budget or a plugin's), else None."""
        config = self.kernel_config
        if config is None:
            return None
        from mas.runtime.edge.gov_chain import admission_refusal

        refusal = admission_refusal(config, io.op, io.correlation_id)
        if refusal is None:
            return None
        return EngineIoReturn(correlation_id=io.correlation_id, response_kind="ERROR", next_step="STOP", text=refusal)

    def _admit_internal_llm(self) -> str | None:
        """Admit and count a completion that does not go through the chokepoint. Returns the refusal, or ``None``."""
        config = self.kernel_config
        if config is None:
            return None
        from mas.runtime.edge.gov_chain import admit_internal_llm

        return admit_internal_llm(config)

    def describe(self) -> CallDescription:
        """The model, sampling and output cap of the next model call (read, never computed)."""
        budget = self.output_limits.budget if self.output_limits is not None else None
        return describe_call(
            model=self.model,
            manifest=self.manifest,
            max_tokens=budget if isinstance(budget, int) and not isinstance(budget, bool) else self.max_tokens,
            temperature=self.temperature,
            reasoning_effort=getattr(self.reasoning, "effort", None),
        )

    async def asummarize_messages(self, messages: list[dict[str, Any]], *, model: str | None = None) -> str:
        """One-off chat completion. The summarizer plugin builds the prompt; the host's model door admitted the call."""
        use_model = (model or self.model or "").strip() or self.model
        logger.info(
            "history summarizer: completing %d message(s) model=%s%s",
            len(messages),
            use_model,
            " (override)" if model and model != self.model else "",
        )
        message, _retries = await self._acomplete_with_truncation_policy(
            messages, tools=None, temperature=0.0, model=use_model
        )
        content = message.get("content") if isinstance(message, dict) else ""
        from mas.runtime.contracts.content_types import text_of

        return text_of(content).strip()

    async def aexchange_snapshot(self, op: str, *, correlation_id: int = 0) -> ExchangeSnapshot:
        """Structured outbound LLM payload or pending tool call. Not a display string.

        ``correlation_id`` is this op's real id when the caller has one (a
        cache-key preview, an exchange-log entry) — assembling messages
        records context-assembly telemetry tagged with whatever id is set on
        ``ctx``, so a preview must pass the real id through rather than
        leaving the previous call's id in place (stale) or zeroing it
        (untraceable): both defeat mapping that telemetry back to its LLM
        call, which matters most on a cache hit, where this preview is the
        only assembly this op ever does.
        """
        if op == "LLM_CALL":
            if self.ctx is not None:
                self.ctx._assembly_correlation_id = correlation_id
            tool_defs = self._tool_defs()
            messages = await self._abuild_messages(tools=tool_defs)
            return ExchangeSnapshot(messages=messages, tools=tool_defs or None)
        if op == "TOOL_CALL":
            return ExchangeSnapshot(
                tool_name=self._pending_tool or "tool",
                arguments=dict(self._pending_tool_args),
            )
        return ExchangeSnapshot()

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        """Pretty-print of the exchange snapshot (cache keys, tests). Not interchange."""
        return format_exchange_snapshot(await self.aexchange_snapshot(op, correlation_id=correlation_id))

    def _take_pending_tool(self, correlation_id: int) -> tuple[str, dict[str, Any]]:
        by_cid = self._pending_tools_by_cid.pop(correlation_id, None)
        if by_cid is not None:
            return str(by_cid[0] or "tool"), dict(by_cid[1] or {})
        tool = self._pending_tool or "tool"
        args = dict(self._pending_tool_args)
        self._pending_tool = ""
        self._pending_tool_args = {}
        return tool, args

    def _in_flight(self) -> Call | None:
        """The tool this engine is dispatching in this context. A parent engine's call is not ours."""
        current = tool_call()
        return current if current is not None and current.meta.get("owner") == id(self) else None

    def _begin_tool_call(self, io: InvokeEngineIo) -> contextvars.Token[Call | None] | None:
        if io.op != "TOOL_CALL":
            return None
        refused = self._admit(io)
        if refused is not None:
            self._refused[io.correlation_id] = refused  # answered by the body, which no tool name announces
            return None
        if self._in_flight() is not None:
            return None
        name, arguments = self._take_pending_tool(io.correlation_id)
        return announce(tool_call_of(name, arguments, owner=id(self), cid=io.correlation_id))

    def _tool_failure_return(self, io: InvokeEngineIo, exc: BaseException) -> EngineIoReturn:
        classified = (
            exc
            if isinstance(exc, ClassifiedFailure)
            else ClassifiedFailure(str(exc), failure_class=FailureClass.APPLICATION, code="TOOL_ERROR")
        )
        pending = self._in_flight()
        tool = pending.name if pending else "tool"
        text = self._unavailable_tool_observation(tool, classified)
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="TOOL_RESULT",
            next_step="LLM_CALL" if self.use_tool_loop else "STOP",
            text=text,
            failure_class=classified.failure_class.value,
            failure_code=classified.code,
            retry_attempts=classified.attempts,
        )

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if io.op == "LLM_CALL":
            await self.atick()
        token = self._begin_tool_call(io)
        try:
            if io.op == "TOOL_CALL" and self._tool_stack is not None:
                return await self._tool_stack.ainvoke(io)
            if self._infra_stack is not None:
                return await self._infra_stack.ainvoke(io)
            return await self._adispatch(io)
        except (ClassifiedFailure, ToolExecutionError) as exc:
            if io.op != "TOOL_CALL":
                raise
            return self._tool_failure_return(io, exc)
        finally:
            if io.op == "TOOL_CALL":
                self._refused.pop(io.correlation_id, None)
            if token is not None:
                CALL.reset(token)

    async def _adispatch(self, io: InvokeEngineIo) -> EngineIoReturn:
        if io.op == "LLM_CALL":
            return await self._allm_call(io)
        if io.op == "TOOL_CALL":
            pending = self._in_flight()
            if pending is None:
                refused = self._refused.pop(io.correlation_id, None) or self._admit(io)
                if refused is not None:
                    return refused
                tool, args = self._take_pending_tool(io.correlation_id)
            else:
                tool, args = pending.name, pending.payload
            user = (self.ctx.last_user_text if self.ctx else "") or ""
            from mas.runtime.driver.executors.tool import aexecute_engine_tool

            LAST_SEND_ROUTE.set(())  # a send that goes through a route table leaves its stamps here
            text = await aexecute_engine_tool(
                tool,
                delegation=self.delegation,
                ctx=self.ctx,
                user=user,
                arguments=args,
                tool_provider=self.tool_provider,
                engine_contracts=self.engine_tool_contracts,
                correlation_id=io.correlation_id,
                caller_call_id=io.call_id,
                placement=self.tool_placement,
                timeout_s=self.tool_timeout_s,
                honour_tool_timeouts=self.enforce_tool_timeouts,
                media_store=self.media_store,
            )
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="TOOL_RESULT",
                next_step="LLM_CALL" if self.use_tool_loop else "STOP",
                text=text,
                cache_events=list(LAST_SEND_ROUTE.get()),  # the link that carried a send, as a tool route does
            )
        if io.op == "MEMORY_OP":
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="MODEL_TEXT",
                next_step="STOP",
                text="Memory updated.",
            )
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="ERROR",
            next_step="STOP",
            text=f"Unsupported operation: {io.op}",
        )

    def _llm_error_return(self, io: InvokeEngineIo, exc: Exception) -> EngineIoReturn:
        """The ERROR return for a provider failure, classified and logged. Sync and async share it."""
        logger.debug("LLM provider call failed", exc_info=True)
        classified = exc if isinstance(exc, ClassifiedFailure) else classify_llm_failure(exc)
        from mas.runtime.reliability.log import LOGGER as reliability_log
        from mas.runtime.reliability.log import extra as reliability_extra

        reliability_log.error(
            "LLM call exhausted (%s %s, %s attempts): %s",
            classified.failure_class.value if isinstance(classified, ClassifiedFailure) else "",
            classified.code if isinstance(classified, ClassifiedFailure) else "",
            classified.attempts if isinstance(classified, ClassifiedFailure) else 0,
            classified,
            extra=reliability_extra(
                target=self.model,
                failure_class=classified.failure_class.value if isinstance(classified, ClassifiedFailure) else "",
                failure_code=classified.code if isinstance(classified, ClassifiedFailure) else "",
                attempt=classified.attempts if isinstance(classified, ClassifiedFailure) else 0,
                outcome="llm_error",
            ),
        )
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="ERROR",
            next_step="STOP",
            text=str(classified) if isinstance(classified, ClassifiedFailure) else classify_llm_http_error(exc),
            offered_tools=list(self._offered_tool_names),
            failure_class=classified.failure_class.value if isinstance(classified, ClassifiedFailure) else "",
            failure_code=classified.code if isinstance(classified, ClassifiedFailure) else "",
            retry_attempts=classified.attempts if isinstance(classified, ClassifiedFailure) else 0,
        )

    async def _allm_call(self, io: InvokeEngineIo) -> EngineIoReturn:
        refused = self._admit(io)
        if refused is not None:
            return refused
        if self.ctx is not None:
            self.ctx._assembly_correlation_id = io.correlation_id
        tool_defs = self._tool_defs()
        messages = await self._abuild_messages(tools=tool_defs)
        tools = tool_defs or None
        stream = self._reasoning_for(io.correlation_id)
        token = _REASONING_STREAM.set(stream)
        io_token = _LLM_IO.set(io)
        try:
            try:
                message, retries = await self._acomplete_with_truncation_policy(
                    messages,
                    tools=tools,
                    temperature=self.temperature,
                )
            except Exception as exc:
                if self.ctx is None or not self._retries_on_overflow() or not is_context_overflow(exc):
                    raise
                # The provider counted more tokens than the estimate: learn the ratio, assemble again (the
                # context manager trims or summarizes to the smaller budget) and retry once.
                self._learn_from_overflow(exc, messages, tool_defs)
                messages = await self._abuild_messages(tools=tool_defs)
                tools = tool_defs or None
                message, retries = await self._acomplete_with_truncation_policy(
                    messages,
                    tools=tools,
                    temperature=self.temperature,
                )
            self._report_final_reasoning(stream, message)
        except asyncio.CancelledError:
            raise
        except TruncatedCompletionError as exc:
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="ERROR",
                next_step="STOP",
                text=str(exc),
                finish_reason="length",
                offered_tools=list(self._offered_tool_names),
            )
        except Exception as exc:
            return self._llm_error_return(io, exc)
        finally:
            _REASONING_STREAM.reset(token)
            _LLM_IO.reset(io_token)

        usage = message.pop("usage", None) or {}
        self._calibrate_token_estimate(usage, messages, tool_defs)
        finish_reason = message.pop("finish_reason", None) or ""
        sent_max_tokens = message.pop("_max_tokens", None)
        cache_status = message.pop("_mas_cache_status", None)
        routed = message.pop("_mas_cache_events", None) or []  # what the exchange stack stamped (routes that failed)
        ret = self._message_to_engine_return(
            io,
            message,
            tool_defs,
            usage,
            finish_reason,
            cache_status=cache_status,
            cache_layer="provider_cache" if cache_status else "",
            cache_events=[*routed, *([{"layer": "provider_cache", "status": cache_status}] if cache_status else [])],
            pricing=dict(self.output_limits.pricing if self.output_limits is not None else {}),
        )
        if sent_max_tokens is None and not retries:
            return ret
        return ret.model_copy(update={"max_tokens": sent_max_tokens, "truncation_retries": retries})

    def _retries_on_overflow(self) -> bool:
        """``spec.context_manager.params.compaction.on_provider_overflow`` (default ``retry``)."""
        cm = ((self.manifest or {}).get("spec") or {}).get("context_manager")
        params = cm.get("params") if isinstance(cm, dict) else None
        compaction = params.get("compaction") if isinstance(params, dict) else None
        mode = compaction.get("on_provider_overflow") if isinstance(compaction, dict) else None
        return mode != "fail"

    def _learn_from_overflow(
        self, exc: BaseException, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
    ) -> None:
        """After a provider overflow error, raise this model's token scale so the next assembly fits.

        The scale becomes the provider's count over the estimate when the error states the count, and at
        least 10% above the previous scale either way (the count can sit one token over the window).
        """
        ctx = self.ctx
        previous = ctx.token_scales.get(self.model, 1.0)
        scale = previous
        reported = context_overflow_input_tokens(exc)
        estimated = estimate_prompt_tokens(messages) + estimate_tool_tokens(tools)
        if reported and estimated > 0:
            scale = max(scale, reported / estimated)
        ctx.token_scales[self.model] = min(4.0, scale * 1.1)
        notes = getattr(ctx, "compaction_notes", None)
        if isinstance(notes, list):
            notes.append(
                {
                    "reason": "overflow",
                    "scope": "request",
                    "model": self.model,
                    "token_scale": round(ctx.token_scales[self.model], 3),
                    "reported_input_tokens": reported,
                }
            )
        logger.warning(
            "LLM prompt exceeded the context window (model=%s); assembling again with token scale %.2f",
            self.model,
            ctx.token_scales[self.model],
        )

    def _calibrate_token_estimate(
        self,
        usage: dict[str, Any],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> None:
        """Remember, for this model, how far the estimate was from what the provider counted.

        The estimate is "characters divided by four" (the one the context trim uses too: messages plus
        tool schemas). The next assembly divides its budget by ``ctx.token_scales[model]``, so a model whose
        tokens are shorter or longer is not over- or under-filled. The first call of a model has no scale (1.0).
        The ratio is clamped to 0.25..4 so one odd count (a cached or truncated prompt) cannot collapse or
        explode the budget. A context shared by agents with the same model keeps the latest call's ratio.
        """
        ctx = self.ctx
        reported = usage.get("prompt_tokens")
        if ctx is None or not isinstance(reported, int) or reported <= 0:
            return
        estimated = estimate_prompt_tokens(messages) + estimate_tool_tokens(tools)
        if estimated <= 0:
            return
        ctx.token_scales[self.model] = min(4.0, max(0.25, reported / estimated))

    async def _acomplete_with_truncation_policy(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        temperature: float | None = None,
        model: str | None = None,
    ) -> tuple[dict[str, Any], int]:
        """Async counterpart to `_complete_with_truncation_policy`."""
        assert self.output_limits is not None
        limits = self.output_limits.fit_to_prompt(estimate_prompt_tokens(messages, tools))
        call_kwargs: dict[str, Any] = {"tools": tools, "temperature": temperature}
        if model is not None:
            call_kwargs["model"] = model
        if limits != self.output_limits:
            call_kwargs["limits"] = limits
        message = await self._achat_completion(messages, **call_kwargs)
        policy = limits.truncation
        retries = 0
        usage = message.get("usage")
        while message.get("finish_reason") == "length" and policy.action == "escalate" and retries < policy.retries:
            nxt = limits.escalated((message.get("usage") or {}).get("completion_tokens"))
            if nxt is None or self._admit_internal_llm() is not None:
                break
            logger.warning(
                "LLM completion truncated (model=%s, max tokens=%s); retrying with %d",
                model or self.model,
                limits.budget,
                nxt,
            )
            retries += 1
            limits = limits.with_budget(nxt)
            message = await self._achat_completion(messages, **{**call_kwargs, "limits": limits})
            usage = sum_usage(usage, message.get("usage"))
        if usage:
            message["usage"] = usage
        if limits.budget is not None:
            message["_max_tokens"] = limits.budget
        if message.get("finish_reason") == "length" and message.get("tool_calls") and policy.action != "ignore":
            # A call cut at the limit has partial or null arguments: running it changes what the model meant.
            # The reply is one unit, so none of its calls run (a complete sibling may depend on the cut one).
            hint = (
                "The retries are used up: raise spec.models[].max_tokens."
                if policy.action == "escalate"
                else "Raise spec.models[].max_tokens or set on_truncation: escalate."
            )
            raise TruncatedCompletionError(
                f"LLM completion truncated inside a tool call at max tokens={limits.budget or 'server default'} "
                f"(model={model or self.model}, retries={retries}); none of the {len(message['tool_calls'])} "
                f"tool call(s) of this reply was run. {hint}"
            )
        if message.get("finish_reason") == "length" and policy.action != "ignore":
            detail = (
                f"LLM completion truncated at max tokens={limits.budget or 'server default'} "
                f"(model={model or self.model}, retries={retries}). Raise spec.models[].max_tokens "
                "or set on_truncation."
            )
            if policy.action == "error":
                raise TruncatedCompletionError(detail)
            logger.warning(detail)
        return message, retries

    def _message_to_engine_return(
        self,
        io: InvokeEngineIo,
        message: dict[str, Any],
        tool_defs: list[dict[str, Any]],
        usage: dict[str, Any],
        finish_reason: str,
        *,
        cache_status: str | None = None,
        cache_layer: str = "",
        cache_events: list[dict[str, str]] | None = None,
        pricing: dict[str, Any] | None = None,
    ) -> EngineIoReturn:
        message = maybe_recover_textual_tool_calls(message, tool_defs, self.tool_call_recovery or frozenset())
        tool_calls = message.get("tool_calls") or []
        provider_state = message.get("provider_state")
        provider_state = dict(provider_state) if isinstance(provider_state, dict) else {}
        if tool_calls and self.use_tool_loop:
            parsed: list[tuple[str, dict[str, Any]]] = []
            for call in tool_calls:
                fn = call.get("function") or {}
                name = str(fn.get("name") or "tool")
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {"raw": raw_args}
                if isinstance(args, dict) and "merged_arg_keys" in (self.tool_call_recovery or ()):
                    args = repair_merged_arg_keys(args)
                parsed.append((name, args))
            if len(parsed) > 1:
                from mas.runtime.schema.ingress import ToolCallSpec

                return EngineIoReturn(
                    correlation_id=io.correlation_id,
                    response_kind="MODEL_TEXT",
                    next_step="PARALLEL_TOOL_CALLS",
                    parallel_tools=tuple(ToolCallSpec(tool_name=name, tool_arguments=args) for name, args in parsed),
                    text="",
                    usage=usage,
                    finish_reason=finish_reason,
                    provider_state=provider_state,
                    offered_tools=tool_def_names(tool_defs),
                    cache_status=cache_status,
                    cache_layer=cache_layer,
                    cache_events=cache_events or [],
                    pricing=pricing or {},
                )
            name, args = parsed[0]
            self._pending_tool = name
            self._pending_tool_args = args
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="MODEL_TEXT",
                next_step="TOOL_CALL",
                tool_name=name,
                tool_arguments=args,
                text="",
                usage=usage,
                finish_reason=finish_reason,
                provider_state=provider_state,
                offered_tools=tool_def_names(tool_defs),
                cache_status=cache_status,
                cache_layer=cache_layer,
                cache_events=cache_events or [],
                pricing=pricing or {},
            )

        from mas.runtime.contracts.content_types import text_of

        text = text_of(message.get("content")).strip()
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="MODEL_TEXT",
            next_step="STOP",
            text=text,
            usage=usage,
            finish_reason=finish_reason,
            offered_tools=tool_def_names(tool_defs),
            cache_status=cache_status,
            cache_layer=cache_layer,
            cache_events=cache_events or [],
            pricing=pricing or {},
        )

    def _reasoning_for(self, correlation_id: int) -> ReasoningStream | None:
        """The reasoning interval of the LLM call ``correlation_id``, reported to observability.

        Each boundary reaches ``record_llm_thinking`` when it happens (the
        provider reports reasoning and answer deltas as they arrive). ``None``
        when nothing records it.
        """
        op = getattr(self.ctx, "observability", None) if self.ctx is not None else None
        record = getattr(op, "record_llm_thinking", None) if op is not None else None
        if not callable(record):
            return None

        def listener(boundary: str, text: str, at: float) -> None:
            record(correlation_id=correlation_id, boundary=boundary, text=text, at=at)

        return ReasoningStream(listener)

    @staticmethod
    def _report_final_reasoning(stream: ReasoningStream | None, message: dict[str, Any]) -> None:
        """Close the interval; report reasoning a provider returned only in its final message.

        A provider that reports no deltas but keeps the reasoning in the message
        (``reasoning.exclude: false``) is reported as received now: a
        zero-length interval. A message without reasoning text reports nothing.
        """
        if stream is None:
            return
        stream.close()
        if not stream.reported:
            stream.received(reasoning_text(message) + think_block_text(message.get("content")))

    async def _abuild_messages(self, *, tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        if self.ctx:
            limits = self.output_limits
            return await assemble_llm_messages(
                self.ctx,
                manifest=self.manifest,
                tools=tools,
                resolved_model=self.model,
                context_window=limits.context_window if limits is not None else None,
                completion_tokens=limits.budget if limits is not None else None,
            )
        return [{"role": "user", "content": "Hello"}]

    def _tool_defs(self) -> list[dict[str, Any]]:
        """OpenAI tool schemas for this agent, and the names recorded on the call."""
        if not self.use_tool_loop:
            self._offered_tool_names = []
            return []
        tool_defs = openai_tools(
            self.manifest,
            base_dir=self.manifest_dir,
            tool_provider=self.tool_provider,
            peer_descriptions=self.delegation_peer_descriptions,
            delegation=getattr(self, "delegation", None),
            ctx=self.ctx,
        )
        self._offered_tool_names = tool_def_names(tool_defs)
        return tool_defs

    def _unavailable_tool_observation(self, tool: str, exc: BaseException) -> str:
        available = ", ".join(self._offered_tool_names) if self._offered_tool_names else "(none)"
        return f"{exc}. Available tools: {available}."

    async def _achat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        api_key: str | None = None,
        temperature: float | None = None,
        model: str | None = None,
        limits: OutputLimits | None = None,
    ) -> dict[str, Any]:
        """Dispatch to ``llm_provider.achat_completion``. Tests may patch this method."""
        limits = limits or self.output_limits or OutputLimits()
        provider = self.llm_provider
        if provider is None:
            raise RuntimeError("no LLM provider configured")
        on_chunk = self.ctx.handles.on_stream_chunk if self.ctx is not None else None
        use_model = (model or self.model or "").strip() or self.model
        self._refresh_live_settings()
        from mas.runtime.contracts.content_types import check_messages_modalities

        check_messages_modalities(use_model, messages)
        kwargs: dict[str, Any] = {
            "model": use_model,
            "messages": messages,
            "tools": tools,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": limits.max_tokens,
            "max_completion_tokens": limits.max_completion_tokens,
            "stream": self.stream,
            "on_stream_chunk": on_chunk,
            "reasoning_effort": self.reasoning.effort,
            "reasoning": self.reasoning,
            "sampling": self.sampling.to_spec_dict() or None,
            "extra_body": self.extra_body or None,
            "reasoning_stream": _REASONING_STREAM.get(),
        }
        if api_key is not None:
            kwargs["api_key"] = api_key
        kwargs = {k: v for k, v in kwargs.items() if v is not None}
        return await self._asend(kwargs)

    async def _asend(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """The provider exchange of one call, through the exchange stack when a shared layer wraps it."""
        stack = self._exchange_stack
        if stack is None:
            return await self._acomplete_once(kwargs)
        from mas.runtime.reliability.classes import RoutesExhausted

        model = str(kwargs.get("model") or "")
        io = _LLM_IO.get() or InvokeEngineIo(correlation_id=0, op="LLM_CALL")
        token = announce(Call("llm", kwargs, f"llm:{model}" if model else ""))
        try:
            ret = await stack.ainvoke(io)
        except RoutesExhausted as exhausted:
            raise exhausted.failures[
                -1
            ].cause from exhausted  # the last failure is the call's (every one is in the chain)
        finally:
            CALL.reset(token)
        if ret.response_kind == "ERROR":
            raise ClassifiedFailure(
                ret.text or "the shared layers refused the LLM call",
                failure_class=FailureClass(ret.failure_class) if ret.failure_class else FailureClass.APPLICATION,
                code=ret.failure_code or "REFUSED",
            )
        result = kwargs.get("_result")
        if not isinstance(result, dict):
            from mas.runtime.layers.pipeline import completion_from_cached_text

            result = completion_from_cached_text(ret.text)  # a cache layer in the stack answered
        result = dict(result)
        if ret.cache_status:
            result["_mas_cache_status"] = ret.cache_status
        if ret.cache_events:
            result["_mas_cache_events"] = list(ret.cache_events)
        return result

    async def _aexchange(self, io: InvokeEngineIo) -> EngineIoReturn:
        """The body of the exchange stack: the call announced by :meth:`_asend`, sent to the provider."""
        from mas.runtime.layers.pipeline import provider_result_return

        payload = llm_payload()
        if payload is None:
            raise RuntimeError("the exchange stack ran without an LLM call in flight")
        return provider_result_return(io, payload, await self._acomplete_once(payload))

    async def _acomplete_once(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        from mas.runtime.contracts.llm_provider import completion_stream

        provider = self.llm_provider
        if provider is None:
            raise RuntimeError("no LLM provider configured")
        kwargs = {k: v for k, v in kwargs.items() if k != "_result"}
        stream_iter = completion_stream(provider)
        # ainvoke is the cancellable path. Stream when the provider can, so
        # cancel lands between tokens and append_partial has a prefix to keep.
        if stream_iter is not None:
            kwargs["stream"] = True
            return await self._achat_completion_streamed(stream_iter, kwargs)
        return await provider.achat_completion(**kwargs)

    async def _achat_completion_streamed(self, stream_iter: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Yielded chunks are obs ``llm_delta``, not Mealy ticks. Cancel between awaits."""
        assembled: dict[str, Any] | None = None
        parts: list[str] = []
        try:
            reasoning = kwargs.get("reasoning_stream")
            async for chunk in stream_iter(**kwargs):
                text = ""
                if isinstance(chunk, dict) and ("role" in chunk or "tool_calls" in chunk) and "delta" not in chunk:
                    assembled = chunk
                    text = str(chunk.get("content") or "")
                elif isinstance(chunk, dict):
                    if reasoning is not None:
                        reasoning.reasoning(reasoning_text(chunk))
                    text = str(chunk.get("delta") or chunk.get("content") or "")
                    parts.append(text)
                else:
                    text = str(chunk)
                    parts.append(text)
                if text:
                    if reasoning is not None:
                        reasoning.answer()
                    self._emit_llm_delta(text)
        except asyncio.CancelledError:
            raise
        if assembled is not None:
            return assembled
        return {"role": "assistant", "content": "".join(parts), "finish_reason": "stop"}

    def _emit_llm_delta(self, text: str) -> None:
        session_id = ids_of(self.ctx)[0] if self.ctx is not None else ""
        if session_id:
            from mas.runtime.driver.inflight import append_partial

            append_partial(session_id, text)
        op = getattr(self.ctx, "observability", None) if self.ctx is not None else None
        record = getattr(op, "record_session", None) if op is not None else None
        if callable(record):
            record("llm_delta", text=text)
