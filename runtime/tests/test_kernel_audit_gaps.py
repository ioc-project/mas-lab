#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Known gaps in how the kernel runs a turn of tool calls, each pinned by one scenario on the real kernel.

Every test feeds events to ``RuntimeKernel.transition`` and asserts what a user of the kernel should see.
A test marked xfail names a defect that is still live; one that passes is a gap that has been fixed.
"""

from __future__ import annotations

from mas.runtime.boundary.gov.ingress_chain import RegisteredIngressPlugin
from mas.runtime.boundary.gov.ingress_plugin import IngressGovDecision
from mas.runtime.boundary.gov.plugin import GovernancePluginChain
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.schema.egress import EmitHitlRequest, InvokeEngineIo
from mas.runtime.schema.governance import GovernanceAction
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import (
    CtxAssemblyComplete,
    EngineIoReturn,
    HitlResolve,
    LifecyclePause,
    LifecycleResume,
    OperatorSteerReceived,
    ToolCallSpec,
    UserInputReceived,
)

ALLOW = (GovDecision.ALLOW, "t", "ok")


class _Rules:
    """A governance plugin that answers each tool call from a script and records every call it judged."""

    def __init__(self, rule=None) -> None:  # noqa: ANN001
        self.rule = rule or (lambda tool, n: ALLOW)
        self.judged: list[str] = []

    def evaluate_egress(self, intent, *, config):  # noqa: ANN001, ARG002
        if intent.op != "TOOL_CALL":
            return ALLOW
        self.judged.append(intent.tool_name)
        return self.rule(intent.tool_name, self.judged.count(intent.tool_name))


class _OnResult:
    """An ingress plugin that gives a scripted verdict on each tool result it sees."""

    plugin_id = "on-result"

    def __init__(self, rule) -> None:  # noqa: ANN001
        self.rule = rule
        self.seen = 0

    def evaluate_ingress(self, intent, *, config):  # noqa: ANN001, ARG002
        if intent.response_kind != "TOOL_RESULT":
            return IngressGovDecision(action=GovernanceAction.ALLOW)
        self.seen += 1
        return IngressGovDecision(action=self.rule(self.seen))


def _kernel(plugin=None, *, ingress=None, **config) -> RuntimeKernel:  # noqa: ANN001, ANN003
    ingress_plugins = (RegisteredIngressPlugin(plugin=ingress),) if ingress is not None else ()
    return RuntimeKernel(
        config=KernelConfig(egress_governance_plugin=plugin, ingress_governance_plugins=ingress_plugins, **config)
    )


def _start_turn(kernel: RuntimeKernel, text: str = "go") -> int:
    """Send a user message through context assembly; return the id of the model call it started."""
    kernel.transition(UserInputReceived(user_turn_id="u", text=text))
    kernel.transition(CtxAssemblyComplete())
    return kernel.q.pending_engine_correlation_id


def _model_asks(kernel: RuntimeKernel, llm_cid: int, *tools: str) -> list:
    """The model answers with these tool calls; return what the kernel emits."""
    specs = tuple(ToolCallSpec(tool_name=t, tool_arguments={"who": t}) for t in tools)
    event = EngineIoReturn(
        correlation_id=llm_cid,
        response_kind="MODEL_TEXT",
        next_step="PARALLEL_TOOL_CALLS" if len(specs) > 1 else "TOOL_CALL",
        parallel_tools=specs if len(specs) > 1 else (),
        tool_name=tools[0] if len(specs) == 1 else "",
        tool_arguments={"who": tools[0]} if len(specs) == 1 else {},
        offered_tools=list(tools),
    )
    return kernel.transition(event).egress


def _tool_cids(egress: list) -> list[int]:
    return [s.correlation_id for s in egress if isinstance(s, InvokeEngineIo) and s.op == "TOOL_CALL"]


def _holds(egress: list) -> list[EmitHitlRequest]:
    return [s for s in egress if isinstance(s, EmitHitlRequest)]


def _result(kernel: RuntimeKernel, cid: int, text: str = "done") -> list:
    event = EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text=text)
    return kernel.transition(event).egress


def _approve(kernel: RuntimeKernel, request_id: int) -> list:
    return kernel.transition(HitlResolve(request_id=request_id, resolution=HitlResolveChoice.ALLOW)).egress


def _answered(kernel: RuntimeKernel) -> list[str]:
    return [ev.tool_name for ev in kernel.run.events if ev.response_kind == "TOOL_RESULT"]


def test_g1_an_approved_call_still_runs_the_later_plugins_of_the_chain() -> None:
    """A human said yes, but a later plugin that now says no still stops the call."""
    first = _Rules(lambda tool, n: (GovDecision.HITL, "ask", "needs a human"))
    second = _Rules(lambda tool, n: ALLOW if n == 1 else (GovDecision.BLOCK, "late", "over the limit"))
    kernel = _kernel(GovernancePluginChain([first, second]))
    egress = _model_asks(kernel, _start_turn(kernel), "alpha")
    (request,) = _holds(egress)
    egress = _approve(kernel, request.request_id)
    assert second.judged == ["alpha", "alpha"]
    assert _tool_cids(egress) == []
    assert any("over the limit" in (ev.text or "") for ev in kernel.run.events)


def test_g1b_a_turn_wide_approval_does_not_hide_a_later_plugin_veto() -> None:
    """After one approval covers the turn, a later plugin can still refuse a later call."""
    first = _Rules(lambda tool, n: (GovDecision.HITL, "ask", "needs a human"))
    second = _Rules(lambda tool, n: (GovDecision.BLOCK, "late", "no beta") if tool == "beta" else ALLOW)
    kernel = _kernel(GovernancePluginChain([first, second]), hitl_once_per_turn=True, parallel_tool_calls=False)
    egress = _model_asks(kernel, _start_turn(kernel), "alpha", "beta")
    (request,) = _holds(egress)
    egress = _approve(kernel, request.request_id)
    (alpha_cid,) = _tool_cids(egress)
    egress = _result(kernel, alpha_cid)
    assert _tool_cids(egress) == []
    assert any("no beta" in (ev.text or "") for ev in kernel.run.events)


def test_g2_a_blocked_result_leaves_nothing_in_the_outbound_wait_set() -> None:
    """When result validation blocks a call, the kernel stops waiting for it."""
    kernel = _kernel(ingress=_OnResult(lambda n: GovernanceAction.BLOCK))
    (cid,) = _tool_cids(_model_asks(kernel, _start_turn(kernel), "alpha"))
    _result(kernel, cid)
    assert [w.correlation_id for w in kernel.q.outbound_waits] == []


def test_g2_a_retried_result_replaces_its_wait_with_the_wait_of_the_new_call() -> None:
    """When result validation asks for a retry, the old call is no longer waited for; only the new one is."""
    kernel = _kernel(ingress=_OnResult(lambda n: GovernanceAction.RETRY if n == 1 else GovernanceAction.ALLOW))
    alpha, beta = _tool_cids(_model_asks(kernel, _start_turn(kernel), "alpha", "beta"))
    egress = _result(kernel, beta)
    (again,) = _tool_cids(egress)
    assert sorted(w.correlation_id for w in kernel.q.outbound_waits) == sorted([alpha, again])


def test_g2b_a_retry_asks_again_for_the_call_that_failed_not_a_sibling() -> None:
    """In a batch, the retry runs the call whose result was refused."""
    plugin = _Rules()
    kernel = _kernel(plugin, ingress=_OnResult(lambda n: GovernanceAction.RETRY if n == 1 else GovernanceAction.ALLOW))
    alpha, beta = _tool_cids(_model_asks(kernel, _start_turn(kernel), "alpha", "beta"))
    plugin.judged.clear()
    egress = _result(kernel, beta)
    (again,) = _tool_cids(egress)
    assert plugin.judged == ["beta"]
    assert kernel.q.pending_tools_by_cid[again][0] == "beta"
    assert alpha in kernel.q.pending_tools_by_cid


def test_g4_a_pause_keeps_a_held_call_answerable_and_it_runs_once_after_resume() -> None:
    """A call waiting for a human survives a pause; the answer given during it is applied only on resume."""
    kernel = _kernel(_Rules(lambda tool, n: (GovDecision.HITL, "ask", "needs a human") if n == 1 else ALLOW))
    (request,) = _holds(_model_asks(kernel, _start_turn(kernel), "alpha"))
    kernel.transition(LifecyclePause())
    assert [h for h in kernel.q.hitl_holds] == [request.request_id]
    assert [w.kind for w in kernel.q.outbound_waits] == ["HITL"]
    assert _tool_cids(_approve(kernel, request.request_id)) == []
    egress = kernel.transition(LifecycleResume()).egress
    assert len(_tool_cids(egress)) == 1
    assert kernel.q.hitl_holds == {}


def test_g6_a_steer_after_a_turn_starts_a_clean_turn_without_its_approval() -> None:
    """The approval that covered the last turn does not carry into the turn a steer starts."""
    kernel = _kernel(_Rules(lambda tool, n: (GovDecision.HITL, "ask", "needs a human")), hitl_once_per_turn=True)
    (request,) = _holds(_model_asks(kernel, _start_turn(kernel), "alpha"))
    (cid,) = _tool_cids(_approve(kernel, request.request_id))
    _result(kernel, cid)
    kernel.transition(
        EngineIoReturn(
            correlation_id=kernel.q.pending_engine_correlation_id,
            response_kind="MODEL_TEXT",
            next_step="STOP",
            text="finished",
        )
    )
    assert kernel.q.hitl_tools_approved_turn
    kernel.transition(
        OperatorSteerReceived(steer_id="s1", context_text="again", source="peer", sender="p", intent="steer")
    )
    assert not kernel.q.hitl_tools_approved_turn
    kernel.transition(CtxAssemblyComplete())
    egress = _model_asks(kernel, kernel.q.pending_engine_correlation_id, "alpha")
    assert len(_holds(egress)) == 1
    assert _tool_cids(egress) == []


def test_g7_nothing_leaves_the_kernel_while_it_is_paused() -> None:
    """A model answer that arrives during a pause starts no tool call."""
    kernel = _kernel(_Rules())
    llm_cid = _start_turn(kernel)
    kernel.transition(LifecyclePause())
    egress = _model_asks(kernel, llm_cid, "alpha", "beta")
    assert _tool_cids(egress) == []
    assert not any(isinstance(s, InvokeEngineIo) for s in egress)
    assert not kernel.q.outbound_waits


def test_g9_a_hold_keeps_the_calls_judged_before_it_and_the_calls_after_it() -> None:
    """In a batch, a call held for a human does not cost the calls around it; each is answered exactly once."""
    plugin = _Rules(lambda tool, n: (GovDecision.HITL, "ask", "needs a human") if tool == "beta" else ALLOW)
    kernel = _kernel(plugin)
    egress = _model_asks(kernel, _start_turn(kernel), "alpha", "beta", "gamma")
    (alpha,) = _tool_cids(egress)
    (request,) = _holds(egress)
    _result(kernel, alpha)
    todo = _tool_cids(_approve(kernel, request.request_id))
    while todo:
        todo += _tool_cids(_result(kernel, todo.pop(0)))
    assert _answered(kernel) == ["alpha", "beta", "gamma"]
    assert plugin.judged.count("alpha") == 1


def test_g10_a_retry_verdict_on_a_call_is_judged_again_and_the_call_runs() -> None:
    """A plugin that says retry once and allow after: the call is dispatched in the same step."""
    plugin = _Rules(lambda tool, n: (GovDecision.RETRY, "again", "not yet") if n == 1 else ALLOW)
    kernel = _kernel(plugin)
    egress = _model_asks(kernel, _start_turn(kernel), "alpha")
    assert plugin.judged == ["alpha", "alpha"]
    assert len(_tool_cids(egress)) == 1


def test_g11_a_blacklisted_tool_is_skipped_and_the_others_still_run() -> None:
    """Blacklisting one tool skips that tool from then on, and no other."""
    plugin = _Rules(lambda tool, n: (GovDecision.BLACKLIST, "bl", "never again") if tool == "alpha" else ALLOW)
    kernel = _kernel(plugin)
    egress = _model_asks(kernel, _start_turn(kernel), "alpha", "beta")
    assert len(_tool_cids(egress)) == 1
    assert kernel.q.tool_blacklist == ("alpha",)
    (beta,) = _tool_cids(egress)
    _result(kernel, beta)
    egress = _model_asks(kernel, kernel.q.pending_engine_correlation_id, "gamma", "beta")
    assert len(_tool_cids(egress)) == 2
