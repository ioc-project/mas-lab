#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Seed an ``llm_cache`` file from the traces of earlier runs.

``llm_call_start`` records the request (``model``, ``messages``, the names of the offered ``tools``) and
``llm_call_end`` the answer (``output``, ``next_step``, ``tool_calls``, ``tokens_used``). The key of a live
call is built from the same request, by the same two functions (``format_llm_messages`` and
``bind_route_cache_key``), so an imported entry is hit exactly when the live call would be.

A call is imported only when:

* its run completed (``result.json`` next to the trace, ``status`` not ``error``);
* the call succeeded (no ``status: error``, no ``failure_class``) and its answer is one the cache keeps
  (a text answer, a tool call or parallel tool calls);
* its request carries ``messages``.

Not recorded in a trace, so not restored: the model's ``provider_state`` (a provider's reasoning state).
The model is keyed by its catalog id; a trace names the model the request asked for, so a call routed through
several endpoints keys on that name.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mas.library.standard.lib.llm.cache import (
    bind_route_cache_key,
    load_cache,
    middleware_cache_serialize,
    persist_cache,
)
from mas.library.standard.lib.tool_cache_import import IMPORTED, ImportReport, iter_trace_files, run_completed
from mas.runtime.contracts.model_catalog import current_catalog
from mas.runtime.driver.obs_tap import format_llm_messages

NAME = "llm"
_KEPT = {"STOP", "TOOL_CALL", "PARALLEL_TOOL_CALLS"}


def _canonical(model: Any) -> str:
    """The catalog id of a model name, as the live layer keys it (no served name: a trace has none)."""
    return current_catalog().canonical(str(model or ""), "")


def llm_key(start: dict[str, Any]) -> str:
    """The cache key the live call of this ``llm_call_start`` has."""
    messages = [m for m in start.get("messages") or [] if isinstance(m, dict)]
    tools = [{"name": str(n)} for n in start.get("tools") or []]
    preview = format_llm_messages(messages, tools=tools or None)
    return bind_route_cache_key(preview, model=_canonical(start.get("model")))


def _value(end: dict[str, Any], model: str) -> Any:
    """The entry the live layer stores for this ``llm_call_end``."""
    calls = [c for c in end.get("tool_calls") or [] if isinstance(c, dict)]
    specs = [
        SimpleNamespace(tool_name=str(c.get("toolName") or ""), tool_arguments=dict(c.get("arguments") or {}))
        for c in calls
    ]
    next_step = str(end.get("next_step") or "STOP")
    first = specs[0] if specs else None
    ret = SimpleNamespace(
        next_step=next_step,
        text=str(end.get("output") or ""),
        tool_name=first.tool_name if first and next_step == "TOOL_CALL" else "",
        tool_arguments=first.tool_arguments if first and next_step == "TOOL_CALL" else {},
        parallel_tools=tuple(specs) if next_step == "PARALLEL_TOOL_CALLS" else (),
        usage=dict(end.get("tokens_used") or {}),
        finish_reason=str(end.get("finish_reason") or ""),
        provider_state=None,
    )
    return middleware_cache_serialize(ret, model=model)


def _calls(trace: Path) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    from mas.library.standard.lib.observability.trace_io import read_events

    starts: dict[str, dict[str, Any]] = {}
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for event in read_events(trace):
        call_id = str(event.get("call_id") or "")
        if event.get("kind") == "llm_call_start" and call_id:
            starts[call_id] = event
        elif event.get("kind") == "llm_call_end" and call_id in starts:
            pairs.append((starts.pop(call_id), event))
    return pairs


def import_llm_traces(
    source: Path,
    *,
    cache_path: Path,
    models: Iterable[str] | None = None,
    dry_run: bool = False,
) -> ImportReport:
    """Seed the ``llm_cache`` file *cache_path* from the traces under *source* (``models``: only these)."""
    wanted = set(models) if models else None
    report = ImportReport()
    cache = load_cache(Path(cache_path))
    for trace in iter_trace_files(source):
        completed = run_completed(trace)
        pairs = _calls(trace)
        for start, end in pairs:
            requested = str(start.get("model") or "")
            model = _canonical(requested)
            if wanted is not None and requested not in wanted and model not in wanted:
                continue
            if not completed:
                report.add(NAME, "run incomplete or failed")
            elif end.get("status") == "error" or end.get("failure_class"):
                report.add(NAME, "call failed")
            elif not start.get("messages"):
                report.add(NAME, "no request in trace")
            elif str(end.get("next_step") or "STOP") not in _KEPT:
                report.add(NAME, "answer not cached")
            elif not str(end.get("output") or "") and not end.get("tool_calls"):
                report.add(NAME, "empty answer")
            else:
                key = llm_key(start)
                if key in cache:
                    report.add(NAME, "already cached")
                else:
                    cache[key] = _value(end, model)
                    report.add(NAME, IMPORTED)
    if not dry_run and report.imported:
        persist_cache(Path(cache_path), cache)
    return report
