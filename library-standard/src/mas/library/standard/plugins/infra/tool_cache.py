#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool cache layer — the same call gets the same answer without running the tool again.

The tool-call twin of ``llm_cache``: the same read-through flow, stores and hit tags
(:class:`~mas.library.standard.lib.call_cache.CallCacheLayer`).

A tool is cached only when its plugin says so: it declares a ``cache_version`` (the attribute of
:class:`~mas.runtime.contracts.tool_contract.ToolContract`). A tool that declares none is never cached, so adding
the layer to a manifest changes no tool that did not ask for it. The ``tools`` and ``exclude`` params narrow the
set further (default: every tool that opted in, except delegation and ``send``).

Key material, as canonical JSON::

    {"tool": <name>,
     "spec": <the running spec's tools entry naming the tool, if any>,
     "arguments": <ToolContract.cache_key(**arguments)>,
     "fingerprint": <ToolContract.cache_fingerprint()>}

The fingerprint is ``v:<cache_version>``; the author bumps the version only when the meaning of the result
changes, and an entry recorded under another version is a miss. A tool with no version (or a provider with no
hook) is never cached, nor is a destructive tool. ``cache_key`` replaces volatile arguments with their content
or returns ``None`` to skip one call. Only successful results are stored: a failed call, a result
``may_cache_result`` rejects or one matching ``uncacheable_patterns`` is not. Each entry keeps the real
call's ``started_at``, ``ended_at`` and ``elapsed_ms``.

``repeat_note`` (optional) is added to a hit that repeats a call the same session already made:
``{template, field}``. ``template`` is formatted with ``{tool}`` and ``{count}`` (how many times the call came
before); for a JSON-object result it goes in ``field`` (default ``note``), otherwise it is appended to the
text. The spec supplies the words; none is built in.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mas.library.standard.lib.call_cache import CallCacheLayer, DirCacheStore, JsonFileCacheStore, material_key
from mas.runtime.contracts.engine import apreview_call
from mas.runtime.layers.call import tool_call
from mas.runtime.layers.pipeline import call_ctx, innermost_call
from mas.runtime.layers.state import running_spec_of
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

TOOL_CACHE_LAYER = "infra_tool_cache"
DEFAULT_EXCLUDE = ("delegate_to_*", "send*")


def tool_key_material(tool: str, spec_entry: Any, key_arguments: Any, fingerprint: str) -> dict[str, Any]:
    """Key material of one tool call (shared by live calls and trace import)."""
    return {"tool": tool, "spec": spec_entry, "arguments": key_arguments, "fingerprint": fingerprint}


def read_write_flags(params: dict[str, Any]) -> tuple[bool, bool]:
    enabled = params.get("enabled")
    default_on = True if enabled is None else enabled is not False
    return params.get("allow_read", default_on) is not False, params.get("allow_write", default_on) is not False


@dataclass
class ToolCacheLayer(CallCacheLayer):
    per = "all"
    call_kinds = ("tool",)
    priority = 100
    layer = TOOL_CACHE_LAYER
    refusal = {"params": {"raise_on_miss": True}, "ops": ("TOOL_CALL",)}

    inner: Any = None
    middleware_id: str = "tool_cache"
    cache_dir: Path | None = None
    cache_path: Path | None = None
    tools: tuple[str, ...] | str = "*"
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    allow_read: bool = True
    allow_write: bool = True
    raise_on_miss: bool = False
    uncacheable_patterns: tuple[str, ...] = ()
    repeat_note: dict[str, Any] | None = None
    _store: Any = field(default=None, init=False)
    _patterns: tuple[re.Pattern[str], ...] = field(default=(), init=False)
    _seen: dict[tuple[Any, str], int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.cache_dir:
            self._store = DirCacheStore(self.cache_dir, layer=self.layer)
        elif self.cache_path:
            self._store = JsonFileCacheStore(self.cache_path, layer=self.layer)
        else:
            raise ValueError("tool_cache needs params.cache_dir (or cache_path)")
        self._patterns = tuple(re.compile(p) for p in self.uncacheable_patterns)

    @classmethod
    def wrap(
        cls, inner: Any, params: dict[str, Any] | None = None, *, call_kinds: tuple[str, ...] | None = None
    ) -> "ToolCacheLayer":
        params = dict(params or {})
        allow_read, allow_write = read_write_flags(params)
        raw_tools = params.get("tools", "*")
        raw_exclude = params.get("exclude")
        note = params.get("repeat_note")
        directory, single = params.get("cache_dir"), params.get("cache_path") or params.get("path")
        wrapped = cls(
            inner=inner,
            cache_dir=Path(str(directory)) if directory else None,
            cache_path=Path(str(single)) if single else None,
            tools=raw_tools if isinstance(raw_tools, str) else tuple(str(t) for t in raw_tools or () if str(t).strip()),
            exclude=DEFAULT_EXCLUDE if raw_exclude is None else tuple(str(x) for x in raw_exclude),
            allow_read=allow_read,
            allow_write=allow_write,
            raise_on_miss=params.get("raise_on_miss", False) is True,
            uncacheable_patterns=tuple(str(p) for p in params.get("uncacheable_patterns") or ()),
            repeat_note={"template": note} if isinstance(note, str) else note if isinstance(note, dict) else None,
        )
        if call_kinds is not None:
            wrapped.call_kinds = call_kinds
        return wrapped

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        return f"[tool_cache]\n{head}".strip() if head else "[tool_cache]"

    # -- which calls, which key ------------------------------------------------

    def _covers(self, tool: str) -> bool:
        if any(fnmatch.fnmatchcase(tool, pattern) for pattern in self.exclude):
            return False
        return self.tools == "*" or tool in self.tools

    def _hook(self, tool: str, name: str) -> Any:
        lookup = getattr(innermost_call(self.inner), "tool_hook", None)
        try:
            return lookup(tool, name) if callable(lookup) else None
        except Exception:
            return None

    def _spec_entry(self, tool: str) -> Any:
        for entry in running_spec_of(call_ctx(self.inner)).get("tools") or []:
            if isinstance(entry, dict) and str(entry.get("name") or "") == tool:
                return entry
        return None

    async def _afind(self, io: InvokeEngineIo) -> tuple[str, Any, Any | None] | None:
        flight = tool_call()
        tool = flight.name if flight is not None else ""
        if flight is None or not tool or not self._covers(tool):
            return None
        arguments = dict(flight.payload or {})
        destructive = self._hook(tool, "is_destructive")
        if callable(destructive) and destructive() is True:
            return None
        key_args: Any = arguments
        cache_key = self._hook(tool, "cache_key")
        if callable(cache_key):
            key_args = cache_key(**arguments)
            if key_args is None:
                return None
        fingerprint_fn = self._hook(tool, "cache_fingerprint")
        fingerprint = str(fingerprint_fn() or "") if callable(fingerprint_fn) else ""
        if not fingerprint:
            return None  # an unversioned tool is never cached
        material = tool_key_material(tool, self._spec_entry(tool), key_args, fingerprint)
        key = material_key(material)
        # What the result check and the repeat count need rides along; none of it is in the key.
        full = {**material, "call_arguments": arguments, "_count": self._count_call(key)}
        return key, full, self._store.get(key) if self.allow_read else None

    def _cacheable(self, io: InvokeEngineIo, ret: EngineIoReturn, material: Any) -> bool:
        if ret.response_kind != "TOOL_RESULT" or ret.failure_code or ret.failure_class:
            return False
        text = str(ret.text or "")
        if any(p.search(text) for p in self._patterns):
            return False
        check = self._hook(str(material.get("tool") or ""), "may_cache_result")
        if not callable(check):
            return True
        try:
            return bool(check(text, **dict(material.get("call_arguments") or {})))
        except Exception:
            return False

    def _serialize(self, ret: EngineIoReturn, material: Any, timing: dict[str, float]) -> Any:
        return {"text": str(ret.text or ""), "next_step": ret.next_step, **timing}

    def _deserialize(self, value: Any, io: InvokeEngineIo, material: Any) -> EngineIoReturn:
        entry = value if isinstance(value, dict) else {"text": str(value)}
        ret = EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="TOOL_RESULT",
            next_step=str(entry.get("next_step") or "LLM_CALL"),
            text=str(entry.get("text") or ""),
            tool_fingerprint=str(material.get("fingerprint") or ""),
        )
        return self._with_repeat_note(ret, str(material.get("tool") or ""), int(material["_count"]))

    def _put(self, key: str, value: Any, material: Any) -> None:
        self._store.put(key, value, material={k: v for k, v in material.items() if not k.startswith("_")})

    def _annotate(self, ret: EngineIoReturn, material: Any) -> EngineIoReturn:
        return ret.model_copy(update={"tool_fingerprint": str(material.get("fingerprint") or "")})

    def _miss_error(self, key: str, material: Any, io: InvokeEngineIo) -> ClassifiedFailure:
        return ClassifiedFailure(
            f"tool_cache miss (raise_on_miss=true) for {material.get('tool')!r} key {key}",
            failure_class=FailureClass.FATAL,
            code="CACHE_MISS",
        )

    # -- repeated calls --------------------------------------------------------

    def _scope(self) -> Any:
        return getattr(call_ctx(self.inner), "session_id", None) or id(self.inner)

    def _count_call(self, key: str) -> int:
        """How many times this session made the same call before (and record this one, hit or not)."""
        slot = (self._scope(), key)
        before = self._seen.get(slot, 0)
        self._seen[slot] = before + 1
        return before

    def _with_repeat_note(self, ret: EngineIoReturn, tool: str, count: int) -> EngineIoReturn:
        spec = self.repeat_note or {}
        template = str(spec.get("template") or "")
        if not template or count < 1:
            return ret
        note = template.format(tool=tool, count=count)
        text = str(ret.text or "")
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            name = str(spec.get("field") or "note")
            payload[name] = f"{note} {payload[name]}" if payload.get(name) else note
            text = json.dumps(payload, indent=2)
        else:
            text = f"{text}\n\n{note}" if text else note
        return ret.model_copy(update={"text": text})
