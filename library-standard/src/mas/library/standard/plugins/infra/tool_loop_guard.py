#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool loop guard layer — a model that repeats the same tool call is steered, then stopped.

Some models re-issue the same tool call (same tool, same arguments) over and over. The layer counts identical
calls, consecutive ones, or with ``window`` those among the last ``window`` calls (so a model that alternates
between two failing calls is caught too):

* at ``repeat_threshold`` the tool result carries a steering note (appended to the result text, so the
  call/result pairing and chat templates stay valid);
* at ``stop_after`` the call is refused, does not run, and the turn ends with ``TOOL_LOOP_DETECTED``.

It counts the calls the model makes, so it sits outside ``tool_cache`` (priority above it): a call the cache
answers is still a repeat. Each step is a ``control`` event (``category: control.loop_guard``, ``control_kind``
``steer`` or ``abort``). A different call starts the count again.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.runtime.contracts.engine import ainvoke_call, apreview_call
from mas.runtime.layers.call import tool_call
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.layers.pipeline import call_ctx
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

DEFAULT_REPEAT_THRESHOLD = 3
DEFAULT_STOP_AFTER = 5
LOOP_GUARD_CATEGORY = "control.loop_guard"
TOOL_LOOP_CODE = "TOOL_LOOP_DETECTED"
_PREVIEW_CHARS = 300


def _preview(text: str) -> str:
    blob = " ".join(str(text or "").split())
    return blob if len(blob) <= _PREVIEW_CHARS else blob[: _PREVIEW_CHARS - 3] + "..."


def tool_call_signature(name: str, arguments: dict[str, Any] | None) -> str:
    """Stable key for "same tool, same arguments"."""
    try:
        args = json.dumps(arguments or {}, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        args = repr(arguments)
    return f"{name}\x00{args}"


def _count(params: dict[str, Any], key: str, default: int) -> int:
    value = params.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"tool_loop_guard.{key} must be an integer >= 0, got {value!r}")
    return value


@dataclass
class ToolLoopGuardLayer(LayerLifecycle):
    """Count identical tool calls; steer the model, then stop the turn."""

    per = "all"
    call_kinds = ("tool",)
    priority = 120
    #: The counts are those of the calls in progress and start again with a different call: a checkpoint is taken
    #: between turns, so there is nothing of ours to restore.
    keeps_state = False
    refusal = {"params": {"repeat_threshold": 0, "stop_after": 2}, "failures": 1, "ops": ("TOOL_CALL",)}

    inner: Any = None
    middleware_id: str = "tool_loop_guard"
    repeat_threshold: int = DEFAULT_REPEAT_THRESHOLD
    stop_after: int = DEFAULT_STOP_AFTER
    window: int = 0
    ignore_args: tuple[str, ...] = ()
    _last: str = field(default="", init=False)
    _streak: int = field(default=0, init=False)
    _recent: deque = field(default_factory=deque, init=False)

    @classmethod
    def wrap(
        cls, inner: Any, params: dict[str, Any] | None = None, *, call_kinds: tuple[str, ...] | None = None
    ) -> "ToolLoopGuardLayer":
        params = dict(params or {})
        wrapped = cls(
            inner=inner,
            repeat_threshold=_count(params, "repeat_threshold", DEFAULT_REPEAT_THRESHOLD),
            stop_after=_count(params, "stop_after", DEFAULT_STOP_AFTER),
            window=_count(params, "window", 0),
            ignore_args=tuple(str(a) for a in params.get("ignore_args") or () if str(a)),
        )
        if call_kinds is not None:
            wrapped.call_kinds = call_kinds
        return wrapped

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        return f"[tool_loop_guard]\n{head}".strip() if head else "[tool_loop_guard]"

    def _span(self) -> str:
        return f"in the last {self.window} calls" if self.window else "in a row"

    def _note_call(self, name: str, arguments: dict[str, Any]) -> int:
        """Record one call; how many identical calls in a row (or in the window) there are now, this one included."""
        if self.ignore_args:
            arguments = {k: v for k, v in arguments.items() if k not in self.ignore_args}
        sig = tool_call_signature(name, arguments)
        if self.window:
            self._recent.append(sig)
            while len(self._recent) > self.window:
                self._recent.popleft()
            self._streak = self._recent.count(sig)
        elif sig == self._last:
            self._streak += 1
        else:
            self._streak = 1
        self._last = sig
        return self._streak

    def _emit(self, control_kind: str, reason: str, *, denied: bool = False, **payload: Any) -> None:
        record = getattr(getattr(call_ctx(self.inner), "observability", None), "record_control", None)
        if not callable(record):
            return
        try:
            record(
                method="loop_guard",
                category=LOOP_GUARD_CATEGORY,
                control_kind=control_kind,
                actor="runtime",
                surface="engine",
                denied=denied,
                reason=reason,
                agent_id=str(getattr(call_ctx(self.inner), "agent_id", "") or ""),
                **payload,
            )
        except Exception:  # observability must never break the call
            pass

    def _abort(self, io: InvokeEngineIo, tool: str) -> EngineIoReturn:
        """The model keeps asking for the same call after it was steered: the call does not run, the turn ends."""
        self._emit(
            "abort",
            f"{self._streak} identical calls to {tool} {self._span()}; the call is refused",
            denied=True,
            tool_name=tool,
            repeats=self._streak,
        )
        return EngineIoReturn(
            correlation_id=io.correlation_id,
            response_kind="ERROR",
            next_step="STOP",
            text=(
                f"{TOOL_LOOP_CODE}: the model called {tool} with the same arguments {self._streak} times "
                f"{self._span()}; the call was refused."
            ),
            failure_class="application",
            failure_code=TOOL_LOOP_CODE,
        )

    def _with_note(self, ret: EngineIoReturn, name: str, arguments: dict[str, Any], streak: int) -> EngineIoReturn:
        if ret.response_kind != "TOOL_RESULT" or not self.repeat_threshold or streak < self.repeat_threshold:
            return ret
        note = (
            f"[loop guard] You have called {name} with these same arguments {streak} times {self._span()} "
            f"({json.dumps(arguments, sort_keys=True, default=str)}) and got this result: "
            f"{_preview(ret.text)!r}. Do not call it again with the same arguments: use this result to answer, "
            "or choose a different action."
        )
        self._emit("steer", f"{streak} identical calls to {name} {self._span()}", tool_name=name, repeats=streak)
        return ret.model_copy(update={"text": f"{ret.text}\n\n{note}" if ret.text else note})

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if not call_kind_matches(io.op, self.call_kinds):
            return await ainvoke_call(self.inner, io)
        flight = tool_call()
        name = flight.name if flight is not None else "tool"
        arguments = dict(flight.payload or {}) if flight is not None else {}
        streak = self._note_call(name, arguments)
        if self.stop_after and streak >= self.stop_after:
            return self._abort(io, name)
        ret = await ainvoke_call(self.inner, io)
        return self._with_note(ret, name, arguments, streak) if streak > 1 else ret
