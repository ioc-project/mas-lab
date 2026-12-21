#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parallel tool egress, several tool calls of one agentic step: the tables ``batch`` and ``member`` of
``kernel.yaml``, carried out. See :mod:`egress_gate` for the base they share with the other carriers."""

from __future__ import annotations

from functools import cached_property

from mas.runtime.boundary.gov.telemetry import get_bound_observability
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.egress_gate import (
    _YES,
    AuthorizedEgress,
    Flow,
    abandon_egress,
    authorize_scheduled_egress,
    commit_egress,
    request_tool,
    schedule_tool_egress,
)
from mas.runtime.kernel.state import DpState, QProduct, RunLedger
from mas.runtime.schema.egress import EgressSymbol, EmitHitlRequest, InvokeEngineIo, RaiseBoundaryError
from mas.runtime.schema.ingress import ToolCallSpec


class _Batch(Flow, events=("batch", "member")):
    """The calls of one reply: each is authorized on its own and registers nothing until every call is decided, so
    an abort on a later call (a plugin error, a session ended) abandons the earlier ones: no wait is left that
    nothing answers, no envelope is left open. A refused call is that call's result, the rest still run. A call
    held for a human stops the batch at it: the calls judged before run now, the ones after wait in the queue."""

    then = "pattern"  # every call refused: the pattern decides what follows, as after a single refused call
    stop = False
    index = 0
    outcome: list[EgressSymbol] = []

    def __init__(self, q: QProduct, run: RunLedger, config: KernelConfig, tools: list[ToolCallSpec]) -> None:
        super().__init__(q, run, config)
        self.tools = tools
        self.authorized: list[tuple[ToolCallSpec, AuthorizedEgress]] = []

    @cached_property
    def ids(self) -> list[str]:
        """The ids the transcript gives the calls of the model reply being scheduled (``call_<reply id>_<index>``).

        A batch is a model reply's only when that reply is the newest row. A batch a design pattern sends itself
        declares no calls: its calls get no id, as a single call it sends (an earlier reply's ids would bind its
        results to calls that are already answered).
        """
        reply = self.run.latest()
        if reply is None or not reply.parallel_tools:
            return [""] * len(self.tools)
        return [f"call_{reply.correlation_id}_{i}" for i in range(len(self.tools))]

    def _name(self, spec: ToolCallSpec) -> None:
        self.q.apply("calls", "pending_tool", name=spec.tool_name, args=spec.tool_arguments)

    def _queue(self, start: int) -> None:
        items = [
            {"tool_name": t.tool_name, "tool_arguments": dict(t.tool_arguments), "call_id": self.ids[start + i]}
            for i, t in enumerate(self.tools[start:])
        ]
        self.q.apply("calls", "queue", items=items)

    def do_schedule(self) -> None:
        self.out = schedule_tool_egress(self.q, self.run, self.config)

    def do_name_first(self) -> None:
        self._name(self.tools[0])

    def do_queue_all(self) -> None:
        self._queue(0)  # one at a time, all of them, in this reply's order; the model is asked once after the last

    def do_forget_batch(self) -> None:
        self.q.apply("calls", "forget_batch")

    def do_begin_siblings(self) -> None:
        # Snapshot the enclosing frame ONCE, before any of these tools' own contract start fires (each judgment
        # starts one synchronously): otherwise each sibling reads whatever the PREVIOUS one just pushed as its
        # parent, chaining them instead of hanging them on the frame that encloses them all.
        obs = get_bound_observability()
        if obs is not None:
            obs.begin_sibling_batch(len(self.tools))

    def do_judge_all(self) -> tuple[str, ...] | None:
        q = self.q
        for index, spec in enumerate(self.tools):
            self.index = index
            self._name(spec)
            q.pending_call_id = self.ids[index]
            request_tool(q)
            self.outcome = outcome = authorize_scheduled_egress(q, self.run, self.config)
            if isinstance(outcome, AuthorizedEgress):
                self.authorized.append((spec, outcome))
                continue
            if any(isinstance(s, RaiseBoundaryError) for s in outcome):
                kind = "error"
            else:
                kind = "held" if any(isinstance(s, EmitHitlRequest) for s in outcome) else "next"
            self.carry("member", kind)
            if self.stop:
                return None
        self.do_commit_authorized()
        return ("started", _YES[self.started is not None], self.then)

    def do_abandon(self) -> None:
        for _spec, pending in self.authorized:
            abandon_egress(pending)

    def do_commit_authorized(self) -> None:
        """Register and emit the calls that passed the chokepoint."""
        q = self.q
        out: list[EgressSymbol] = []
        for spec, pending in self.authorized:
            for sym in commit_egress(q, pending):
                if isinstance(sym, InvokeEngineIo) and sym.op == "TOOL_CALL":
                    q.apply("calls", "register", cid=sym.correlation_id, kind="TOOL", op="TOOL_CALL")
                    q.apply("calls", "bind", cid=sym.correlation_id, name=spec.tool_name, args=spec.tool_arguments)
                    out.append(sym)
        if out:
            q.scheduled_egress = "NONE"
            q.dp = DpState.AWAITING_INGRESS
            q.peer("waiting_tool")
        self.started = out or None

    def do_queue_rest(self) -> None:
        self._queue(self.index + 1)

    def say_outcome(self) -> None:
        self.out.extend(self.outcome)

    def say_stop(self) -> None:
        self.stop = True


def schedule_parallel_tools_egress(
    q: QProduct,
    run: RunLedger,
    config: KernelConfig,
    tools: list[ToolCallSpec],
) -> list[EgressSymbol]:
    """Run gov/chokepoint per tool; emit allowed InvokeEngineIo, feed denials back (the table ``batch``)."""
    batch = _Batch(q, run, config, tools)
    batch.carry(
        "batch", "none" if not tools else "one" if len(tools) == 1 else "many", _YES[config.parallel_tool_calls]
    )
    return batch.out
