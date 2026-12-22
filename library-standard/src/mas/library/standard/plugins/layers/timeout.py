#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Timeout layer: a call that has not answered in ``timeout_s`` fails as a transient ``TIMEOUT``.

Opt-in (no default step; ``timeout_s`` is 30 when the step gives none). It bounds one attempt of a model call, a
tool call or a send, so it sits under retry (which may try again) and over the leaf. The deadline is the layer's
``timeout_s``, or the ``deadline_s`` the call announced when that is shorter. A failure is typed, so a retry layer above
it and a breaker see a transient failure of the target, never a bare ``TimeoutError``.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.runtime.contracts.engine import ainvoke_call, apreview_call
from mas.runtime.layers.call import CALL
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.layers.target import call_target
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

DEFAULT_TIMEOUT_S = 30.0

PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"timeout_s": {"type": "number", "exclusiveMinimum": 0, "default": DEFAULT_TIMEOUT_S}},
}


class TimeoutLayer(LayerLifecycle):
    PARAMS_SCHEMA: ClassVar = PARAMS_SCHEMA
    per = "destination"
    call_kinds = ("llm", "tool", "send")
    priority = 55
    refuses = False
    keeps_state = False

    def __init__(self, inner: Any = None, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        super().__init__()
        if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or timeout_s <= 0:
            raise ValueError(f"timeout layer: timeout_s must be a positive number, got {timeout_s!r}")
        self.inner = inner
        self.timeout_s = float(timeout_s)

    @classmethod
    def build(cls, inner: Any, params: dict[str, Any] | None, call_kinds: tuple[str, ...] | None) -> "TimeoutLayer":
        return cls(inner=inner, timeout_s=(params or {}).get("timeout_s", DEFAULT_TIMEOUT_S))

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        label = f"[timeout {self.timeout_s:g}s]"
        return f"{label}\n{head}".strip() if head else label

    def _deadline(self) -> float:
        call = CALL.get()
        announced = call.meta.get("deadline_s") if call is not None else None
        if isinstance(announced, (int, float)) and not isinstance(announced, bool) and announced > 0:
            return min(self.timeout_s, float(announced))
        return self.timeout_s

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if not call_kind_matches(io.op, self.call_kinds):
            return await ainvoke_call(self.inner, io)
        deadline = self._deadline()
        try:
            async with asyncio.timeout(deadline):
                return await ainvoke_call(self.inner, io)
        except TimeoutError as exc:
            target = call_target(self.inner, io) or io.op
            raise ClassifiedFailure(
                f"call to {target} did not answer in {deadline:g}s",
                failure_class=FailureClass.TRANSIENT,
                code="TIMEOUT",
            ) from exc
