#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Governance and observability at the boundary of a loop, with the chokepoints that already exist."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.library.standard.plugins.governance.no_undeclared_tool import NoUndeclaredToolPlugin
from mas.library.standard.plugins.governance.policy import PolicyPlugin
from mas.library.standard.plugins.loop.governed import GovernedLoop
from mas.runtime.contracts.agent_loop import LoopDenied, LoopError, LoopReply, LoopTask
from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.driver.obs_tap import ObservabilityOperator
from mas.runtime.edge.gov_chain import GovernancePluginChain, RegisteredIngressPlugin
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction


@dataclass
class FakeLoop:
    loop_id: str = "fake-harness"
    reply: LoopReply = field(default_factory=lambda: LoopReply(text="done"))
    error: Exception | None = None
    seen: list[LoopTask] = field(default_factory=list)
    closed: int = 0

    def run(self, task: LoopTask) -> LoopReply:
        self.seen.append(task)
        if self.error is not None:
            raise self.error
        return self.reply

    def close(self) -> None:
        self.closed += 1


class Collector:
    def __init__(self) -> None:
        self.transitions: list = []

    def on_transition(self, transition) -> None:
        self.transitions.append(transition)

    def sessions(self, kind: str) -> list:
        return [t for t in self.transitions if t.boundary_kind == "session" and t.mealy_symbol == kind]


class DenyTask:
    """A Control that refuses tasks naming a forbidden word: it reads the task from the tool arguments."""

    plugin_id = "deny-task@v1"

    def __init__(self, word: str = "forbidden") -> None:
        self.word = word
        self.seen: list = []

    def evaluate_egress(self, intent, *, config):
        self.seen.append(intent)
        if intent.op == "TOOL_CALL" and self.word in (intent.tool_arguments or {}).get("task", ""):
            return GovDecision.BLOCK, self.plugin_id, f"task mentions {self.word!r}"
        return GovDecision.ALLOW, self.plugin_id, "clean"


def governed(inner, plugin=None, observer=None, **config):
    cfg = KernelConfig(egress_governance_plugin=plugin, **config)
    return GovernedLoop(inner, config=cfg, observer=observer, agent_id="front")


def test_a_task_is_judged_as_a_tool_call_named_for_the_loop_and_then_runs() -> None:
    plugin = DenyTask()
    inner = FakeLoop()
    reply = governed(inner, plugin).run(LoopTask(text="hello", context_id="s", turn_id="t", caller="alice"))
    assert reply.text == "done"
    (intent,) = plugin.seen
    assert (intent.op, intent.tool_name) == ("TOOL_CALL", "loop:fake-harness")
    assert intent.tool_arguments == {"task": "hello", "session_id": "s", "task_id": "t", "caller": "alice"}
    assert intent.offered_tools == ("loop:fake-harness",)


def test_a_blocked_task_never_reaches_the_loop() -> None:
    inner = FakeLoop()
    with pytest.raises(LoopDenied) as raised:
        governed(inner, DenyTask()).run(LoopTask(text="this is forbidden"))
    assert raised.value.decision == "BLOCK"
    assert raised.value.policy == "deny-task@v1"
    assert inner.seen == []


def test_existing_controls_apply_unchanged_budget_caps_loop_calls() -> None:
    inner = FakeLoop()
    loop = governed(inner, BudgetPlugin(max_tool_calls=2))
    loop.run(LoopTask(text="1"))
    loop.run(LoopTask(text="2"))
    with pytest.raises(LoopDenied) as raised:
        loop.run(LoopTask(text="3"))
    assert raised.value.decision == "TERMINATE"
    assert len(inner.seen) == 2


def test_a_loop_call_does_not_share_an_id_with_a_kernel_call() -> None:
    """Kills: loop calls numbered 1, 2, ... like the kernel's, so one is taken for a call already counted."""
    from mas.runtime.contracts.governance import EgressIntentView
    from mas.runtime.edge.gov_chain import evaluate_egress_at_chokepoint
    from mas.runtime.state.accounting import ACCOUNTING_MAP

    plugin = BudgetPlugin(max_tool_calls=2)
    cfg = KernelConfig(egress_governance_plugin=plugin)
    # the kernel judged its own tool call 1: the budget has one call left
    evaluate_egress_at_chokepoint(EgressIntentView(op="TOOL_CALL", destructive=False, correlation_id=1), config=cfg)
    loop = GovernedLoop(FakeLoop(), config=cfg, agent_id="front")
    loop.run(LoopTask(text="one"))  # the second call of the budget
    accounting = cfg.state.owned(ACCOUNTING_MAP)
    assert accounting.count("TOOL_CALL") == 2
    with pytest.raises(LoopDenied) as raised:
        loop.run(LoopTask(text="over"))
    assert raised.value.decision == "TERMINATE"


def test_spec_budget_refuses_a_loop_call_over_its_ceiling() -> None:
    """Kills: a ceiling that answers instead of ending the run (spec.budget) that a loop never asks."""
    from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec

    cfg = build_kernel_config(parse_gov_spec(None), agent_spec={"budget": {"max_tool_calls": 1}})
    inner = FakeLoop()
    loop = GovernedLoop(inner, config=cfg, agent_id="front")
    loop.run(LoopTask(text="one"))
    with pytest.raises(LoopDenied) as raised:
        loop.run(LoopTask(text="two"))
    assert raised.value.reason == "Budget exceeded: max tool calls reached."
    assert len(inner.seen) == 1


def test_a_chain_of_controls_stops_at_the_first_refusal() -> None:
    chain = GovernancePluginChain([NoUndeclaredToolPlugin(), DenyTask(), BudgetPlugin(max_tool_calls=9)])
    inner = FakeLoop()
    assert governed(inner, chain).run(LoopTask(text="fine")).text == "done"
    with pytest.raises(LoopDenied):
        governed(inner, chain).run(LoopTask(text="forbidden"))


def test_a_hold_has_no_one_to_ask_so_it_refuses() -> None:
    inner = FakeLoop()
    with pytest.raises(LoopDenied) as raised:
        governed(inner, PolicyPlugin(hitl_on_tool=True)).run(LoopTask(text="x"))
    assert raised.value.decision == "HITL"
    assert inner.seen == []


def test_a_governance_plugin_that_raises_refuses_the_task() -> None:
    class Broken:
        def evaluate_egress(self, intent, *, config):
            raise RuntimeError("boom")

    inner = FakeLoop()
    with pytest.raises(LoopDenied, match="boom"):
        governed(inner, Broken()).run(LoopTask(text="x"))
    assert inner.seen == []


def test_ingress_sees_the_kind_of_the_response_and_can_refuse_it() -> None:
    @dataclass
    class BlockResults:
        plugin_id: str = "block-results"
        kinds: list = field(default_factory=list)

        def evaluate_ingress(self, intent, *, config):
            self.kinds.append(intent.response_kind)
            return IngressGovDecision(action=GovernanceAction.BLOCK, message="no results")

    ingress = BlockResults()
    cfg = KernelConfig(ingress_governance_plugins=(RegisteredIngressPlugin(plugin=ingress),))
    inner = FakeLoop()
    with pytest.raises(LoopDenied, match="no results"):
        GovernedLoop(inner, config=cfg).run(LoopTask(text="x"))
    assert ingress.kinds == ["TOOL_RESULT"]
    assert len(inner.seen) == 1


def test_a_loop_failure_is_not_judged_and_is_recorded() -> None:
    observer = ObservabilityOperator()
    collector = Collector()
    observer.subscribe(collector)
    inner = FakeLoop(error=LoopError("harness down"))
    with pytest.raises(LoopError, match="harness down"):
        governed(inner, None, observer).run(LoopTask(text="x", context_id="s"))
    (call_error,) = [t for t in collector.sessions("loop_call") if t.attributes["phase"] == "error"]
    assert call_error.attributes["loop"] == "fake-harness"
    assert call_error.attributes["error"] == "harness down"


def test_boundary_events_carry_the_loop_and_the_harness_events() -> None:
    observer = ObservabilityOperator()
    collector = Collector()
    observer.subscribe(collector)
    inner = FakeLoop(reply=LoopReply(text="the answer", events=({"kind": "tool_call", "name": "grep"},)))
    governed(inner, DenyTask(), observer).run(LoopTask(text="q", context_id="s1", turn_id="t1", parent_call_id="p"))

    (user_input,) = collector.sessions("user_input")
    assert user_input.attributes["text"] == "q"
    assert user_input.attributes["loop"] == "fake-harness"
    assert user_input.attributes["call_id"] == "front-t1-exec"
    assert user_input.attributes["parent_call_id"] == "p"
    (response,) = collector.sessions("agent_response")
    assert response.attributes["text"] == "the answer"
    assert response.attributes["loop"] == "fake-harness"
    phases = [t.attributes["phase"] for t in collector.sessions("loop_call")]
    assert phases == ["start", "end"]
    (event,) = collector.sessions("loop_event")
    assert event.attributes["event"] == {"kind": "tool_call", "name": "grep"}
    assert event.attributes["loop"] == "fake-harness"
    egress = [e for e in observer.events if e.kind.value == "governance.decision"]
    assert [(e.payload["hook"], e.payload["decision"]) for e in egress] == [("egress", "ALLOW"), ("ingress", "ALLOW")]
    assert egress[0].payload["op"] == "TOOL_CALL"
    assert egress[0].policy_name == "deny-task@v1"


def test_a_denied_task_is_recorded_as_denied_with_the_policy() -> None:
    observer = ObservabilityOperator()
    collector = Collector()
    observer.subscribe(collector)
    with pytest.raises(LoopDenied):
        governed(FakeLoop(), DenyTask(), observer).run(LoopTask(text="forbidden"))
    (denied,) = [t for t in collector.sessions("loop_call") if t.attributes["phase"] == "denied"]
    assert denied.attributes["decision"] == "BLOCK"
    assert denied.attributes["policy"] == "deny-task@v1"
    assert collector.sessions("agent_response") == []


def test_close_reaches_the_inner_loop() -> None:
    inner = FakeLoop()
    governed(inner).close()
    assert inner.closed == 1
