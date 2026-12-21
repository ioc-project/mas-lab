#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tool scheduler layer — bound the concurrent calls of a group of tools, across processes.

The tool-call twin of ``llm_scheduler``: the same shared slot store (one lock file for the host, calls
served in arrival order), with the bucket named by the tool's group instead of the model. Off unless declared,
and only for the tools its groups cover. Put it inside ``tool_cache`` so a cache hit never waits for a slot.

Queue time is not execution time: the engine's tool timeout, which bounds the body this layer wraps, starts after
the slot is taken. The return carries ``queue_wait_ms`` and ``exec_ms``. A call that waits or runs long is
reported on ``mas.library.standard.tool_scheduler`` and as a ``control`` event.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from mas.library.standard.lib.call_watch import watching
from mas.library.standard.lib.llm_scheduler import acquire_async, release
from mas.library.standard.lib.stack.call import LayerLifecycle
from mas.library.standard.lib.tool_scheduler import ToolSchedulerPolicy
from mas.runtime.contracts.engine import ainvoke_call, apreview_call
from mas.runtime.layers.call_kinds import call_kind_matches
from mas.runtime.layers.pipeline import call_ctx
from mas.runtime.layers.target import tool_in_flight_name
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.schema.ingress import EngineIoReturn

logger = logging.getLogger(__name__)

CONTROL_CATEGORY = "control.tool_scheduler"


@dataclass
class ToolSchedulerLayer(LayerLifecycle):
    """Hold a slot of the tool's group while ``inner`` runs the tool."""

    per = "destination"
    call_kinds = ("tool",)
    priority = 40
    refuses = False
    keeps_state = False

    inner: Any = None
    policy: ToolSchedulerPolicy | None = None
    middleware_id: str = "tool_scheduler"

    @classmethod
    def wrap(
        cls, inner: Any, params: dict[str, Any] | None = None, *, call_kinds: tuple[str, ...] | None = None
    ) -> "ToolSchedulerLayer":
        wrapped = cls(inner=inner, policy=ToolSchedulerPolicy.from_params(params))
        if call_kinds is not None:
            wrapped.call_kinds = call_kinds
        return wrapped

    def _agent_id(self) -> str:
        return str(getattr(call_ctx(self.inner), "agent_id", "") or "")

    def _emit(self, control_kind: str, reason: str, **payload: Any) -> None:
        """Log *reason* and report it as a control event; observability never breaks the call."""
        logger.log(logging.WARNING if control_kind == "stuck" else logging.INFO, "tool_scheduler: %s", reason)
        record = getattr(getattr(call_ctx(self.inner), "observability", None), "record_control", None)
        if not callable(record):
            return
        try:
            record(
                method="tool_scheduler",
                category=CONTROL_CATEGORY,
                control_kind=control_kind,
                actor="runtime",
                surface="engine",
                reason=reason,
                agent_id=self._agent_id(),
                **payload,
            )
        except Exception:
            logger.debug("tool_scheduler control event failed", exc_info=True)

    async def aexchange_preview(self, op: str, *, correlation_id: int = 0) -> str:
        head = await apreview_call(self.inner, op, correlation_id=correlation_id)
        return f"[tool_scheduler]\n{head}".strip() if head else "[tool_scheduler]"

    async def ainvoke(self, io: InvokeEngineIo) -> EngineIoReturn:
        pol = self.policy
        tool = tool_in_flight_name()
        group = pol.group_for(tool) if pol is not None and tool and call_kind_matches(io.op, self.call_kinds) else None
        if pol is None or group is None:
            return await ainvoke_call(self.inner, io)
        bucket, slots = group.bucket(tool), pol.slots(group)
        began = time.monotonic()
        async with watching(
            pol.queue_info_after_s,
            pol.warn_every_s,
            lambda s: self._emit(
                "queued",
                f"tool {tool} queued {s:.0f}s for group {bucket}",
                tool_name=tool,
                group=bucket,
                waited_s=round(s, 3),
            ),
        ):
            key = await acquire_async(policy=slots, bucket=bucket, name="tool_scheduler")
        started = time.monotonic()
        try:
            async with watching(
                pol.warn_after_s,
                pol.warn_every_s,
                lambda s: self._emit(
                    "stuck",
                    f"tool {tool} still executing after {s:.0f}s in group {bucket}",
                    tool_name=tool,
                    group=bucket,
                    elapsed_s=round(s, 3),
                ),
            ):
                ret = await ainvoke_call(self.inner, io)
        finally:
            release(key, policy=slots)
        return ret.model_copy(
            update={
                "queue_wait_ms": round((started - began) * 1000.0, 3),
                "exec_ms": round((time.monotonic() - started) * 1000.0, 3),
            }
        )
