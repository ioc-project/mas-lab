#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the loop and the executors share: the world of one agent run, and the records a feed leaves.

The world holds what the kernel does not (it holds the run, the executors' own bindings and a few counters). An executor
reads it and writes only what it owns; the kernel state is reached through ``kernel`` and never copied into a command.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from mas.runtime.contracts.context_host import ContextHost, new_context_host
from mas.runtime.contracts.hitl_responder import HitlResponder
from mas.runtime.contracts.observability import ExchangePlugin
from mas.runtime.driver.coordination import ChokepointCoordinator
from mas.runtime.driver.obs_tap import ObservabilityOperator
from mas.runtime.driver.simulated import SimulatedEngine
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.egress import EgressSymbol, EmitClientResponse, EmitHitlRequest, RaiseBoundaryError
from mas.runtime.schema.ingress import IngressSymbol
from mas.runtime.spec.defaults import DEFAULT_MAX_AUTO_STEPS

ExchangeKind = Literal["user_in", "user_out", "llm_request", "llm_response", "tool_call", "tool_result", "gov_block"]


@dataclass
class ExchangeRecord:
    """One USER<->AGENT<->LLM<->TOOL hop. Typed fields only; pretty-print is a view."""

    kind: ExchangeKind
    text: str = ""
    ts_mono: float = 0.0
    ts_wall: str = ""
    agent_id: str = ""
    correlation_id: int | None = None
    op: str | None = None
    response_kind: str | None = None
    finish_reason: str | None = None
    next_step: str | None = None
    tool_name: str | None = None
    tool_arguments: dict[str, Any] | None = None
    semantics: dict[str, Any] | None = None
    destructive: bool = False
    model: str | None = None
    messages: list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None
    engine_raw: str = ""
    policy_name: str | None = None
    caller_agent_id: str | None = None  # set on user_in/user_out of a delegated turn (a peer is the other end)
    cache_status: str | None = None
    cache_layer: str = ""
    usage: dict[str, Any] | None = None  # provider token usage of an llm_response


@dataclass
class DriverStep:
    ingress: IngressSymbol
    egress: list[EgressSymbol]


@dataclass
class DriverTrace:
    steps: list[DriverStep] = field(default_factory=list)
    client_responses: list[EmitClientResponse] = field(default_factory=list)
    hitl_requests: list[EmitHitlRequest] = field(default_factory=list)
    boundary_errors: list[RaiseBoundaryError] = field(default_factory=list)
    rejected_ingress: list[IngressSymbol] = field(default_factory=list)
    awaiting_hitl: bool = False
    observability_events: list = field(default_factory=list)
    exchanges: list[ExchangeRecord] = field(default_factory=list)


@dataclass
class World:
    """The kernel and what is bound around it. ``session_id`` is the id of the run: it follows the last
    ``UserInputReceived`` (a caller that sets none gets a fresh one per message), and is independent of
    observability."""

    kernel: RuntimeKernel
    hitl: HitlResponder | None = None
    engine: SimulatedEngine | None = None
    ctx: ContextHost | None = field(default_factory=new_context_host)
    observability: ObservabilityOperator | None = field(default_factory=ObservabilityOperator)
    coordination: ChokepointCoordinator | None = field(default_factory=ChokepointCoordinator)
    max_auto_steps: int | None = DEFAULT_MAX_AUTO_STEPS
    agent_id: str = "agent"
    caller_agent_id: str = ""  # a delegated turn answers this caller, not the user
    exchange_plugins: list[ExchangePlugin] = field(default_factory=list)  # additive, read-only subscribers
    capture_engine_io: bool = False
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    tool_by_cid: dict[int, str] = field(default_factory=dict, repr=False)
    semantics_by_cid: dict[int, dict[str, Any]] = field(default_factory=dict, repr=False)
    task_id: str = field(default="", repr=False)  # of the turn being processed, carried on every transition
    upstream_cid: int | None = field(default=None, repr=False)
    gov_seq: int = field(default=0, repr=False)
    seen_seq: int = field(default=0, repr=False)  # the last row of the ledger before the step in progress
