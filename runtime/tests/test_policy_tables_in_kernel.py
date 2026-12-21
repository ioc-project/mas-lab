#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Policy tables stand on the hooks of the real kernel: a call the model asks for meets them before it leaves."""

from __future__ import annotations

from pathlib import Path

from mas.runtime.kernel.orchestrator import RuntimeKernel
from mas.runtime.machines import policy, spec
from mas.runtime.schema.egress import EmitHitlRequest, InvokeEngineIo
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import CtxAssemblyComplete, EngineIoReturn, HitlResolve, UserInputReceived

EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "examples" / "policies"


def kernel(*names: str) -> RuntimeKernel:
    tables = [spec.load_file(EXAMPLES / f"{n}.machine.yaml") for n in names]
    return RuntimeKernel(policies=policy.PolicySet(tables))


def model_asks(k: RuntimeKernel, tool: str, **args):
    """The model's answer to the question of the turn is a tool call; returns what the kernel sends next."""
    out = k.transition(UserInputReceived(user_turn_id="t", text="please"))
    out = k.transition(CtxAssemblyComplete())
    cid = k.q.outbound_waits[0].correlation_id
    return (
        k.transition(
            EngineIoReturn(
                correlation_id=cid,
                response_kind="MODEL_TEXT",
                next_step="TOOL_CALL",
                tool_name=tool,
                tool_arguments=args,
            )
        ).egress
        or out.egress
    )


def kinds(egress) -> list[str]:
    return [type(e).__name__ for e in egress]


def test_a_refund_below_100_goes_out_and_one_above_waits_for_a_human() -> None:
    small = model_asks(kernel("refund_needs_manager"), "refund", amount=40)
    assert any(isinstance(e, InvokeEngineIo) and e.op == "TOOL_CALL" for e in small)
    big = model_asks(kernel("refund_needs_manager"), "refund", amount=250)
    assert kinds(big) == ["EmitHitlRequest"]


def test_the_managers_yes_lets_the_held_refund_go_and_covers_that_one_refund() -> None:
    k = kernel("refund_needs_manager")
    held = model_asks(k, "refund", amount=250)
    request = next(e for e in held if isinstance(e, EmitHitlRequest))
    sent = k.transition(HitlResolve(request_id=request.request_id, resolution=HitlResolveChoice.ALLOW)).egress
    assert any(isinstance(e, InvokeEngineIo) and e.op == "TOOL_CALL" for e in sent)
    # the yes was spent on that one refund: the next one above 100 asks again
    assert k.policies.encode() == {"refund_needs_manager": {"approval": "none"}}


def test_tool_b_before_tool_a_is_refused_and_the_model_is_told() -> None:
    k = kernel("b_after_a")
    egress = model_asks(k, "b")
    assert not any(isinstance(e, InvokeEngineIo) and e.op == "TOOL_CALL" for e in egress)
    assert k.run.latest() is not None and k.run.latest().tool_name == "b"  # a refusal row answers the call


def test_no_policy_tables_means_the_chain_is_exactly_what_it_was() -> None:
    k = RuntimeKernel()
    assert k.config.egress_governance_plugin is None
    assert kernel("refund_needs_manager").config.egress_governance_plugin is not None


def test_a_policy_chain_still_runs_the_governance_plugin_of_the_config() -> None:
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.kernel.coupling import GovDecision

    class HoldTools:
        plugin_id = "hold-tools"

        def evaluate_egress(self, intent, *, config):  # noqa: ARG002
            held = intent.op == "TOOL_CALL"
            return (GovDecision.HITL if held else GovDecision.ALLOW), self.plugin_id, "every tool call is held"

    k = RuntimeKernel(
        config=KernelConfig(egress_governance_plugin=HoldTools()),
        policies=policy.PolicySet([spec.load_file(EXAMPLES / "b_after_a.machine.yaml")]),
    )
    egress = model_asks(k, "a")  # the policy allows tool a; the config's own plugin still holds every tool call
    assert kinds(egress) == ["EmitHitlRequest"]
