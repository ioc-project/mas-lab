#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Seed a ``tool_cache`` directory from the traces of earlier runs.

Each run's ``events.jsonl`` holds every tool call's input (``tool_call_start``
``arguments``) and output (``tool_call_end`` ``output``). :func:`import_tool_traces`
pairs them by ``call_id`` and stores a pair only when:

* the run completed (``result.json`` next to the trace, ``status`` not
  ``error``; a timed-out or invalid run is skipped);
* the call succeeded by the live rule (no ``failure_code``, the tool's
  ``may_cache_result`` agrees, no ``uncacheable_patterns`` match);
* the tool's ``cache_key`` hook accepts the call (``None`` or an exception
  skips the entry; nothing is guessed);
* the version recorded on ``tool_call_end`` (``tool_fingerprint``,
  ``v:<cache_version>``) equals the current tool's. A call recorded before
  versions existed is skipped unless ``assume_versions`` names its tool.

The key is computed by the same function as live calls
(:func:`tool_key_material` + :func:`material_key`), so an imported entry is
hit exactly when the live call would be.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mas.library.standard.lib.call_cache import DirCacheStore, material_key
from mas.library.standard.lib.observability.trace_io import read_events
from mas.library.standard.plugins.infra.tool_cache import tool_key_material

IMPORTED = "imported"


@dataclass
class ImportReport:
    counts: Counter = field(default_factory=Counter)  # (tool, outcome) -> n

    def add(self, tool: str, outcome: str) -> None:
        self.counts[(tool, outcome)] += 1

    @property
    def imported(self) -> int:
        return sum(n for (_tool, outcome), n in self.counts.items() if outcome == IMPORTED)

    def lines(self) -> list[str]:
        return [f"{tool}\t{outcome}\t{n}" for (tool, outcome), n in sorted(self.counts.items())]


def iter_trace_files(source: Path) -> Iterator[Path]:
    """Every ``events.jsonl`` under *source* (following run-dir ``traces`` links), once."""
    source = Path(source)
    if source.is_file():
        yield source
        return
    seen: set[str] = set()
    for dirpath, _dirnames, filenames in os.walk(source, followlinks=True):
        if "events.jsonl" in filenames:
            path = Path(dirpath) / "events.jsonl"
            real = os.path.realpath(path)
            if real not in seen:
                seen.add(real)
                yield path


def run_completed(trace: Path) -> bool:
    for candidate in (trace.parent.parent / "result.json", Path(os.path.realpath(trace)).parent.parent / "result.json"):
        if candidate.is_file():
            try:
                result = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            return isinstance(result, dict) and str(result.get("status") or "ok") != "error"
    return False


def _pairs(trace: Path) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    starts: dict[str, dict[str, Any]] = {}
    for event in read_events(trace):  # a trace may be zstd-compressed under the same name
        call_id = str(event.get("call_id") or "")
        if event.get("kind") == "tool_call_start" and call_id:
            starts[call_id] = event
        elif event.get("kind") == "tool_call_end" and call_id in starts:
            yield starts.pop(call_id), event


def _hook_lookup(hooks: Any) -> Any:
    def hook(tool: str, name: str) -> Any:
        lookup = getattr(hooks, "tool_hook", None)
        try:
            return lookup(tool, name) if callable(lookup) else None
        except Exception:
            return None

    return hook


def _event_timing(start: dict[str, Any], end: dict[str, Any]) -> dict[str, float]:
    try:
        started = float(start.get("timestamp"))
        ended = float(end.get("timestamp"))
    except (TypeError, ValueError):
        return {}
    return {"started_at": started, "ended_at": ended, "elapsed_ms": round((ended - started) * 1000.0, 3)}


def _pair_key(
    tool: str,
    start: dict[str, Any],
    end: dict[str, Any],
    *,
    hook: Any,
    spec_entries: dict[str, Any],
    assume_versions: dict[str, str],
    unversioned_as_current: bool = False,
) -> tuple[str, dict[str, Any]] | str:
    """``(key, material)`` exactly as a live call would key it, or a skip reason."""
    if hook(tool, "cache_key") is None and hook(tool, "cache_fingerprint") is None:
        return "tool not in the given manifests"
    destructive = hook(tool, "is_destructive")
    if callable(destructive) and destructive() is True:
        return "destructive tool"
    fingerprint_fn = hook(tool, "cache_fingerprint")
    current = str(fingerprint_fn() or "") if callable(fingerprint_fn) else ""
    if not current:
        return "tool has no cache_version"
    recorded = str(end.get("tool_fingerprint") or "")
    if not recorded and tool in assume_versions:
        recorded = f"v:{assume_versions[tool]}"
    if not recorded and unversioned_as_current:
        recorded = current
    if not recorded:
        return "no tool version in trace (use --assume-version)"
    if recorded != current:
        return "tool version mismatch"
    arguments = dict(start.get("arguments") or {})
    key_fn = hook(tool, "cache_key")
    try:
        key_args = key_fn(**arguments) if callable(key_fn) else arguments
    except Exception:
        return "cache_key raised"
    if key_args is None:
        return "cache_key returned None"
    material = tool_key_material(tool, spec_entries.get(tool), key_args, current)
    return material_key(material), material


def import_tool_traces(
    source: Path,
    *,
    cache_dir: Path,
    hooks: Any,
    tools: Iterable[str] | None = None,
    spec_entries: dict[str, Any] | None = None,
    uncacheable_patterns: Iterable[str] = (),
    assume_versions: dict[str, str] | None = None,
    dry_run: bool = False,
) -> ImportReport:
    """Seed *cache_dir* from traces under *source*. ``hooks.tool_hook(name, hook)`` gives tool hooks.

    *assume_versions* maps a tool to the ``cache_version`` its unversioned
    (older) trace calls are taken to have; without it such calls are skipped.
    """
    wanted = set(tools) if tools else None
    patterns = [re.compile(p) for p in uncacheable_patterns]
    store = DirCacheStore(cache_dir, layer="infra_tool_cache")
    report = ImportReport()
    hook = _hook_lookup(hooks)
    versions = dict(assume_versions or {})

    for trace in iter_trace_files(source):
        completed = run_completed(trace)
        for start, end in _pairs(trace):
            tool = str(start.get("tool_name") or end.get("tool_name") or "")
            if not tool or (wanted is not None and tool not in wanted):
                continue
            if not completed:
                report.add(tool, "run incomplete or failed")
                continue
            if end.get("cache_status") == "hit":
                report.add(tool, "already a cache hit")
                continue
            if end.get("failure_code"):
                report.add(tool, "tool call failed")
                continue
            arguments = dict(start.get("arguments") or {})
            text = str(end.get("output") or "")
            if any(p.search(text) for p in patterns):
                report.add(tool, "uncacheable result")
                continue
            check = hook(tool, "may_cache_result")
            try:
                if callable(check) and not check(text, **arguments):
                    report.add(tool, "uncacheable result")
                    continue
            except Exception:
                report.add(tool, "may_cache_result raised")
                continue
            keyed = _pair_key(tool, start, end, hook=hook, spec_entries=spec_entries or {}, assume_versions=versions)
            if isinstance(keyed, str):
                report.add(tool, keyed)
                continue
            key, material = keyed
            if store.get(key) is not None:
                report.add(tool, "already cached")
                continue
            if not dry_run:
                store.put(
                    key,
                    {"text": text, "next_step": "LLM_CALL", **_event_timing(start, end)},
                    material={**material, "call_arguments": arguments, "source": str(trace)},
                )
            report.add(tool, IMPORTED)
    return report


def cached_calls_in_run(
    run_dir: Path,
    *,
    cache_dir: Path,
    hooks: Any,
    spec_entries: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Tool calls of a run whose key is in the cache, with the stored original duration.

    Use it to find runs that were answered from the cache (their trace
    duration is near zero) and rerun them for a final dataset.
    """
    store = DirCacheStore(cache_dir, layer="infra_tool_cache")
    hook = _hook_lookup(hooks)
    rows: list[dict[str, Any]] = []
    for trace in iter_trace_files(run_dir):
        for start, end in _pairs(trace):
            tool = str(start.get("tool_name") or end.get("tool_name") or "")
            # Lookup only: an unversioned call is keyed with the current version.
            keyed = _pair_key(
                tool,
                start,
                end,
                hook=hook,
                spec_entries=spec_entries or {},
                assume_versions={},
                unversioned_as_current=True,
            )
            if isinstance(keyed, str):
                continue
            key, _material = keyed
            value = store.get(key)
            if value is None:
                continue
            stored = value if isinstance(value, dict) else {}
            rows.append(
                {
                    "trace": str(trace),
                    "call_id": str(start.get("call_id") or ""),
                    "tool": tool,
                    "arguments": dict(start.get("arguments") or {}),
                    "trace_elapsed_ms": _event_timing(start, end).get("elapsed_ms"),
                    "cached_elapsed_ms": stored.get("elapsed_ms"),
                    "key": key,
                }
            )
    return rows


def hooks_from_manifests(manifests: Iterable[Path], *, overlays: Iterable[Path] = ()) -> tuple[Any, dict[str, Any]]:
    """Tool hooks and ``spec.tools`` entries from agent manifests (tools instantiated as declared)."""
    from mas.ctl.runtime_cli import load_merged_agent_manifest
    from mas.runtime.registry.tool_servers import build_manifest_tool_provider
    from mas.runtime.spec.tool_refs import tools_with_resolved_names

    providers: list[Any] = []
    entries: dict[str, Any] = {}
    for path in manifests:
        path = Path(path).resolve()
        doc, _ = load_merged_agent_manifest(
            path, overlays=tuple(str(Path(o).resolve()) for o in overlays), validate=False
        )
        spec = (doc or {}).get("spec") or {}
        tools_spec = list(spec.get("tools") or [])
        for entry in tools_spec:
            if isinstance(entry, dict) and entry.get("name"):
                entries.setdefault(str(entry["name"]), entry)
        if not tools_spec:
            continue
        provider = build_manifest_tool_provider(
            tools_with_resolved_names(tools_spec, path.parent), path.parent, app_root=path.parent
        )
        provider.initialize(ctx=None)
        providers.append(provider)

    class _Hooks:
        def tool_hook(self, tool: str, name: str) -> Any:
            for provider in providers:
                fn = provider.tool_hook(tool, name, ctx=None)
                if fn is not None:
                    return fn
            return None

    return _Hooks(), entries


__all__ = ["ImportReport", "cached_calls_in_run", "hooks_from_manifests", "import_tool_traces", "iter_trace_files"]
