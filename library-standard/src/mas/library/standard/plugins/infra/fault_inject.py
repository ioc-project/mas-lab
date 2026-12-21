#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Fault-injection infra middleware — chaos-lite in front of any provider."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.runtime.contracts.engine import ainvoke_call, apreview_call
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.reliability.classes import FailureClass
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn


@dataclass
class FaultInjectMiddleware(LayerLifecycle):
    """Inject random LLM failures — chaos-lite in front of any provider.

    ``rate`` is the chance that a call is failed. Each injected failure takes the next code of ``status_codes`` in
    turn (the list is used round-robin, from the first), so a list of codes is exercised in order: 429 and 5xx are
    transient failures, any other code an application failure.
    """

    per = "destination"
    call_kinds = ("llm",)
    priority = 20
    stores_llm_responses = False
    # At a rate of one every model call is failed, and none is sent on.
    refusal = {"params": {"rate": 1.0, "seed": 1}, "ops": ("LLM_CALL",)}

    inner: Any
    middleware_id: str = "fault_inject"
    rate: float = 0.0
    status_codes: list[int] = field(default_factory=lambda: [503])
    message: str = "injected fault"
    seed: int | None = None
    _rng: Any = field(default=None, init=False, repr=False)
    _injected: int = field(default=0, init=False, repr=False)  # failures injected so far: picks the next code

    @classmethod
    def wrap(
        cls,
        inner: Any,
        params: dict[str, Any] | None = None,
        *,
        call_kinds: tuple[str, ...] | None = None,
    ) -> "FaultInjectMiddleware":
        params = dict(params or {})
        rate = float(params.get("rate") or params.get("failure_rate") or 0.0)
        codes_raw = params.get("status_codes") or params.get("errors") or [503]
        codes = [int(c) for c in codes_raw] if isinstance(codes_raw, list) else [503]
        msg = str(params.get("message") or "injected fault")
        seed = params.get("seed")
        wrapped = cls(
            inner=inner,
            rate=max(0.0, min(1.0, rate)),
            status_codes=codes,
            message=msg,
            seed=None if seed is None else int(seed),
        )
        if call_kinds is not None:
            wrapped.call_kinds = call_kinds
        return wrapped

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed) if self.seed is not None else None

    def _draw(self) -> float:
        return self._rng.random() if self._rng is not None else random.random()

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        label = f"[fault_inject middleware rate={self.rate}]"
        return f"{label}\n{head}".strip() if head else label

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        if call_kind_matches(io.op, self.call_kinds) and self.rate > 0 and self._draw() < self.rate:
            code = self.status_codes[self._injected % len(self.status_codes)] if self.status_codes else 503
            self._injected += 1
            return EngineIoReturn(
                correlation_id=io.correlation_id,
                response_kind="ERROR",
                next_step="STOP",
                text=f"{code}: {self.message}",
                failure_class=(
                    FailureClass.TRANSIENT if code == 429 or code >= 500 else FailureClass.APPLICATION
                ).value,
                failure_code=str(code),
            )
        return await ainvoke_call(self.inner, io)
