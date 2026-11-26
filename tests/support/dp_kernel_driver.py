#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Drive a deterministic design pattern through the real kernel, answering its delegate calls by hand."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from mas.runtime.boundary.delegation.policy import parse_delegate_tool_name
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.egress import EmitClientResponse, InvokeEngineIo
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, UserInputReceived


@dataclass
class Call:
    cid: int
    agent: str
    task: str


@dataclass
class Driver:
    kernel: RuntimeKernel
    calls: list[Call] = field(default_factory=list)  # every delegate call sent, in order
    open: list[Call] = field(default_factory=list)  # the calls not answered yet
    answer: str | None = None
    model_calls: int = 0

    def _collect(self, egress: list) -> None:
        q = self.kernel.q
        for sym in egress:
            if isinstance(sym, EmitClientResponse):
                self.answer = sym.content
            if not isinstance(sym, InvokeEngineIo):
                continue
            if sym.op == "LLM_CALL":
                self.model_calls += 1
                continue
            name, args = q.pending_tools_by_cid.get(sym.correlation_id) or (q.pending_tool_name, q.pending_tool_args)
            call = Call(sym.correlation_id, parse_delegate_tool_name(name) or name, str(args.get("task", "")))
            self.calls.append(call)
            self.open.append(call)

    def feed(self, event) -> None:
        self._collect(self.kernel.transition(event).egress)

    def start(self, text: str, turn: str = "u1") -> None:
        self.feed(UserInputReceived(user_turn_id=turn, text=text))
        self.feed(CtxAssemblyComplete(collect_id=turn))

    def reply(self, agent: str, text: str, **kw) -> None:
        call = next(c for c in self.open if c.agent == agent)
        self.open.remove(call)
        fields = {"response_kind": "TOOL_RESULT", "next_step": "STOP", "text": text, **kw}
        self.feed(EngineIoReturn(correlation_id=call.cid, **fields))

    def restored(self) -> Driver:
        """The same session in a new kernel with a new plugin instance, from a checkpoint taken now."""
        kernel = RuntimeKernel(config=self.kernel.config, plugin=type(self.kernel.plugin)())
        kernel.restore(json.loads(json.dumps(self.kernel.snapshot())))
        return Driver(kernel=kernel, calls=list(self.calls), open=list(self.open))


def driver(plugin_cls: type, peers: list, *, params: dict | None = None, **cfg) -> Driver:
    spec: dict = {"communication": {"peers": peers}}
    if params is not None:
        spec["design_pattern"] = {"type": "x", "params": params}
    cfg.setdefault("parallel_tool_calls", True)
    config = KernelConfig(agent_spec=spec, agent_id="lead", **cfg)
    return Driver(kernel=RuntimeKernel(config=config, plugin=plugin_cls()))
