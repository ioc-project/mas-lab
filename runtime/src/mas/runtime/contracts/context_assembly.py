#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The assembly of the model's messages: dispatch to the ``assembler`` plugin, the pairing check of a provider payload,
and the telemetry of an assembly. The kernel does not choose a history policy: it asks the registry ``assembler``,
asserts layer-1 pairing, records the assembly, and after each turn asks the same plugin to rewrite stored history."""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import UTC, datetime
from typing import Any

from mas.runtime.aio import settle
from mas.runtime.contracts.content_types import estimate_prompt_tokens, estimate_tool_tokens
from mas.runtime.contracts.session_handles import ids_of
from mas.runtime.driver.executors import clock
from mas.runtime.registry import get_registry


def cached_assembler(ctx: Any, manifest: dict | None) -> Any:
    """Registry ``assembler`` (default ``assembler``), cached per ctx."""
    if manifest is getattr(ctx, "_assembly_assembler_manifest", None):
        cached = getattr(ctx, "_assembly_assembler", None)
        if cached is not None:
            return cached
    plugin = get_registry().create("assembler", manifest=manifest)
    ctx._assembly_assembler = plugin
    ctx._assembly_assembler_manifest = manifest
    return plugin


def _accepts_keyword(fn: Any, name: str) -> bool:
    """Keep optional runtime hints additive for custom assembler plugins."""
    try:
        parameters = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters)


def _archive_request_meta(ctx: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Telemetry for the covering set used to assemble this LLM request."""
    store = getattr(ctx, "conversation_chunks", None)
    covering_ids = getattr(store, "covering_ids", None)
    covering = list(covering_ids()) if callable(covering_ids) else []
    view = getattr(store, "view_id", "") if callable(covering_ids) else ""
    prefix = ""
    if messages and messages[0].get("role") == "system":
        from mas.runtime.contracts.content_types import text_of

        prefix = text_of(messages[0].get("content") or "")
    prefix_hash = hashlib.sha256(prefix.encode()).hexdigest()[:16] if prefix else ""
    reused = bool(prefix_hash) and prefix_hash == getattr(ctx, "last_system_prefix_hash", None)
    try:
        ctx.last_archive_view_id = view
        ctx.last_system_prefix_hash = prefix_hash
        ctx.last_system_prefix_reused = reused
    except (AttributeError, TypeError):
        pass
    return {
        "archive_view_id": view,
        "archive_covering_ids": covering,
        "system_prefix_hash": prefix_hash,
        "system_prefix_reused": reused,
    }


def _openai_tool_names(tools: list[dict[str, Any]] | None) -> list[str] | None:
    """Function names from an OpenAI ``tools`` array. ``None`` if not recorded."""
    if tools is None:
        return None
    names: list[str] = []
    for tool in tools:
        fn = tool.get("function") if isinstance(tool, dict) else None
        name = str((fn or {}).get("name") or "") if isinstance(fn, dict) else ""
        if name:
            names.append(name)
    return names


def _assembly_key(
    correlation_id: int,
    messages: list[dict[str, Any]],
    tool_names: list[str] | None,
) -> tuple[Any, ...]:
    """Comparable identity of one assembly (correlation id, messages, tools)."""
    return (
        correlation_id,
        json.dumps(messages, sort_keys=True, default=str, separators=(",", ":")),
        tuple(tool_names or ()),
    )


def _remember_assembly(ctx: Any, key: tuple[Any, ...]) -> bool:
    """Remember *key* on ``ctx``. Return True if it is new (should be recorded).

    One LLM call is assembled up to three times; only the first report is kept.
    A later assembly with a different key is new and is still recorded.
    """
    if getattr(ctx, "_recorded_assembly_key", None) == key:
        return False
    try:
        ctx._recorded_assembly_key = key
    except (AttributeError, TypeError):
        pass
    return True


async def assemble_llm_messages(
    ctx: Any,
    *,
    manifest: dict | None = None,
    correlation_id: int = 0,
    tools: list[dict[str, Any]] | None = None,
    resolved_model: str | None = None,
    context_window: int | None = None,
    completion_tokens: int | None = None,
) -> list[dict[str, Any]]:
    """Build OpenAI-shaped messages via the registered assembler plugin."""
    plugin = cached_assembler(ctx, manifest)
    assemble = getattr(plugin, "assemble_messages", None)
    if not callable(assemble):
        raise TypeError(f"{type(plugin).__name__} is not a context assembler (missing assemble_messages)")
    assemble_kwargs: dict[str, Any] = {
        "manifest": manifest,
        "correlation_id": correlation_id,
        "tools": tools,
    }
    for name, value in (
        ("resolved_model", resolved_model),
        ("context_window", context_window),
        ("completion_tokens", completion_tokens),
    ):
        if _accepts_keyword(assemble, name):
            assemble_kwargs[name] = value
    ctx.context_usage_trimmed = {}  # the assembler fills it only when it drops messages: never stale
    messages = await settle(assemble(ctx, **assemble_kwargs))
    assert_provider_payload(messages)

    archive_meta = _archive_request_meta(ctx, messages)
    obs = getattr(ctx, "observability", None)
    cid = correlation_id or int(getattr(ctx, "_assembly_correlation_id", 0) or 0)
    tool_names = _openai_tool_names(tools)
    if obs is not None and messages and not _remember_assembly(ctx, _assembly_key(cid, messages, tool_names)):
        obs = None
    context_usage = record_context_assembly(
        obs,
        correlation_id=cid,
        messages=messages,
        turn_index=int(getattr(ctx, "turn_index", 0) or 0),
        agent_id=ids_of(ctx)[1] or "agent",
        tools=tool_names,
        tool_schemas=tools,
        model=resolved_model or "",
        context_window=context_window,
        completion_reserve=completion_tokens,
        context_parts=getattr(ctx, "context_usage_parts", None),
        trimmed=ctx.context_usage_trimmed,
        archive_view_id=archive_meta["archive_view_id"],
        archive_covering_ids=archive_meta["archive_covering_ids"],
        system_prefix_hash=archive_meta["system_prefix_hash"],
        system_prefix_reused=archive_meta["system_prefix_reused"],
    )
    try:
        ctx.last_context_usage = context_usage
    except (AttributeError, TypeError):
        pass
    return messages


async def compact_committed_history(ctx: Any, *, manifest: dict | None = None) -> None:
    """Ask the assembler plugin to rewrite stored history to its recency cap."""
    resolved = manifest if manifest is not None else getattr(ctx, "manifest", None)
    plugin = cached_assembler(ctx, resolved)
    compact = getattr(plugin, "compact_committed_history", None)
    if not callable(compact):
        return
    await settle(compact(ctx, manifest=resolved))


class ProviderPayloadError(ValueError):
    """Assembled ``messages[]`` violate tool-call / tool-result pairing."""


def tool_call_pairs(messages: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """Return (declared tool_call ids, tool-result ids)."""
    declared = {str(c["id"]) for m in messages if m.get("tool_calls") for c in m["tool_calls"] if c.get("id")}
    returned = {str(m["tool_call_id"]) for m in messages if m.get("role") == "tool" and m.get("tool_call_id")}
    return declared, returned


def consecutive_tool_result_count(messages: list[dict[str, Any]], assistant_index: int) -> int:
    """How many ``role=tool`` rows follow ``messages[assistant_index]``."""
    n = 0
    j = assistant_index + 1
    while j < len(messages) and messages[j].get("role") == "tool":
        n += 1
        j += 1
    return n


def assert_provider_payload(messages: list[dict[str, Any]]) -> None:
    """Sendable payload: each tool call has exactly one result, immediately after it.

    Raises :class:`ProviderPayloadError` (survives ``python -O``). Custom
    ``spec.assembler`` plugins must produce a paired payload.
    """
    declared, returned = tool_call_pairs(messages)
    orphan = returned - declared
    if orphan:
        raise ProviderPayloadError(f"orphan tool results: {orphan}")
    for i, msg in enumerate(messages):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            n_use = len([c for c in msg["tool_calls"] if c.get("id")])
            n_res = consecutive_tool_result_count(messages, i)
            if n_res != n_use:
                raise ProviderPayloadError(f"tool results {n_res} != tool calls {n_use} at messages[{i}]")
        if msg.get("role") == "tool":
            prev = messages[i - 1] if i else None
            if prev is None:
                raise ProviderPayloadError("tool result at start of payload")
            prev_role = prev.get("role")
            if prev_role not in {"assistant", "tool"}:
                raise ProviderPayloadError(f"tool result at messages[{i}] follows role={prev_role!r}")
            if prev_role == "assistant" and not prev.get("tool_calls"):
                raise ProviderPayloadError(f"tool result at messages[{i}] follows a text-only assistant")


def _preview(text: str, *, limit: int = 120) -> str:
    blob = str(text or "").strip()
    if len(blob) <= limit:
        return blob
    return blob[: limit - 3] + "..."


def _token_estimate(text: str) -> int:
    return max(1, len(str(text or "")) // 4)


def _message_source(msg: dict[str, Any], *, index: int, layer: str) -> str:
    role = str(msg.get("role") or "?")
    if role == "system":
        from mas.runtime.contracts.content_types import text_of

        if text_of(msg.get("content") or "").startswith("[Conversation summary —"):
            return "conversation/summarized"
        return "context/system"
    if role == "tool":
        return f"{layer}/tool_result"
    if role == "assistant" and msg.get("tool_calls"):
        return f"{layer}/tool_call"
    if role == "assistant":
        return f"{layer}/assistant"
    if role == "user":
        return f"{layer}/user"
    return f"{layer}/{role}"


def segments_from_messages(
    messages: list[dict[str, Any]],
    *,
    layer: str = "assembled",
) -> list[dict[str, Any]]:
    """Build L4-compatible segment dicts from OpenAI-shaped messages."""
    segments: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        role = str(msg.get("role") or "?")
        from mas.runtime.contracts.content_types import text_of

        content = text_of(msg.get("content") or "", media="placeholder")
        if role == "assistant" and msg.get("tool_calls"):
            calls = msg.get("tool_calls") or []
            names = []
            for call in calls:
                fn = (call.get("function") or {}) if isinstance(call, dict) else {}
                names.append(str(fn.get("name") or "?"))
            content = f"tool_calls: {', '.join(names)}"
        segments.append(
            {
                "part_id": clock.fresh_id(),
                "role": role,
                "source": _message_source(msg, index=idx, layer=layer),
                "section_id": f"{layer}/{idx}/{role}",
                "index": idx,
                "tokens": _token_estimate(content),
                "content_preview": _preview(content),
                "tool_call_id": msg.get("tool_call_id") or "",
                "retained": True,
            }
        )
    return segments


def record_context_mutation(
    observability: Any | None,
    *,
    action: str,
    turn_index: int = 0,
    correlation_id: int = 0,
    role: str = "",
    call_id: str = "",
    content: str = "",
    committed_count: int = 0,
    wm_count: int = 0,
    op: str = "",
) -> None:
    """Log working-memory / turn-history mutations (state that affects the next LLM call).

    ``op`` (e.g. "LLM_CALL"/"TOOL_CALL"), when the mutation is caused by one
    specific engine-op result (see driver.py's two ``wm_append`` call sites),
    lets ``_resolve_transition_ids`` resolve a real ``parent_call_id`` via the
    same ``_interval_call_id`` mechanism that op's own ENGINE_IO/ENGINE_IO_RETURN
    pair uses. Turn/session-scoped mutations (turn_start, wm_clear, ...) have
    no single owning call and correctly leave this blank — "no parent" is the
    honest answer for those, not something to approximate.
    """
    if observability is None:
        return
    record = getattr(observability, "record_context_mutation", None)
    if not callable(record):
        return
    record(
        action=action,
        turn_index=turn_index,
        correlation_id=correlation_id,
        role=role,
        call_id=call_id,
        content_preview=_preview(content),
        committed_count=committed_count,
        wm_count=wm_count,
        op=op,
    )


def record_context_assembly(
    observability: Any | None,
    *,
    correlation_id: int,
    messages: list[dict[str, Any]],
    turn_index: int = 0,
    agent_id: str = "agent",
    tools: list[str] | None = None,
    tool_schemas: list[dict[str, Any]] | None = None,
    model: str = "",
    context_window: int | None = None,
    completion_reserve: int | None = None,
    context_parts: list[dict[str, Any]] | None = None,
    trimmed: dict[str, Any] | None = None,
    archive_view_id: str = "",
    archive_covering_ids: list[str] | None = None,
    system_prefix_hash: str = "",
    system_prefix_reused: bool = False,
) -> dict[str, Any]:
    """Log the exact messages[] snapshot sent to the LLM (pre-call).

    ``tools`` is the function names from the OpenAI ``tools`` array on that
    same request. ``None`` means the caller did not record them.
    """
    segments = segments_from_messages(messages)
    tool_tokens = estimate_tool_tokens(tool_schemas)
    estimated_prompt_tokens = estimate_prompt_tokens(messages, tool_schemas)
    breakdown: dict[str, int] = {"tool_definitions": tool_tokens}
    for segment in segments:
        source = str(segment.get("source") or "conversation")
        breakdown[source] = breakdown.get(source, 0) + int(segment.get("tokens") or 0)
    reserve = max(0, int(completion_reserve or 0))
    remaining = max(0, context_window - estimated_prompt_tokens - reserve) if context_window else None
    usage = {
        "captured_at": datetime.fromtimestamp(clock.wall(), UTC).isoformat(),
        "model": str(model or ""),
        "context_window": context_window,
        "estimated_prompt_tokens": estimated_prompt_tokens,
        "completion_reserve": reserve,
        "estimated_remaining_tokens": remaining,
        "fill_ratio": (estimated_prompt_tokens / context_window) if context_window else None,
        "token_breakdown": breakdown,
        "context_parts": [
            {
                "source": str(part.get("source") or ""),
                "section_id": str(part.get("section_id") or ""),
                "role": str(part.get("role") or ""),
                "placement": str(part.get("placement") or ""),
                "tokens": max(0, int(part.get("tokens") or 0)),
                "pinned": bool(part.get("pinned", False)),
            }
            for part in (context_parts or [])
        ],
        "trimmed": dict(trimmed or {}),  # what the token budget dropped from this prompt; empty when it dropped nothing
        "archive_view_id": str(archive_view_id or ""),
        "archive_covering_ids": list(archive_covering_ids or []),
        "system_prefix_hash": str(system_prefix_hash or ""),
        "system_prefix_reused": bool(system_prefix_reused),
    }
    if observability is None or not messages:
        return usage
    record = getattr(observability, "record_context_assembled", None)
    if not callable(record):
        return usage
    record(
        correlation_id=correlation_id,
        turn_index=turn_index,
        agent_id=agent_id,
        messages=messages,
        segments=segments,
        total_tokens=sum(s.get("tokens") or 0 for s in segments),
        tools=tools,
        context_usage=usage,
    )
    return usage


def record_engine_llm_return(
    observability: Any | None,
    *,
    correlation_id: int,
    text: str,
    next_step: str = "STOP",
) -> None:
    if observability is None:
        return
    record = getattr(observability, "record_engine_llm_return", None)
    if not callable(record):
        return
    record(correlation_id=correlation_id, text=text, next_step=next_step)
