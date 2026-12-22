#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A governance TERMINATE says why: the client reads the boundary error, and it used to be empty."""

from __future__ import annotations

from typing import Any

from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.contracts.governance_judge import Verdict
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import RequestCtxAssembly


class _Stop:
    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        return GovDecision.TERMINATE, "stop-plugin", "ceiling reached: 3 of 3 calls used"


class _Ceiling:
    """A ceiling that is reached: its verdict says the reason is one the client is told."""

    text = "ceiling reached: 3 of 3 calls used"

    def admission_refusal(self, op: str, cid: int | None, *, config: Any, internal: bool = False) -> str | None:  # noqa: ARG002
        return self.text

    def evaluate_egress(self, intent: Any, *, config: Any) -> Verdict:  # noqa: ARG002
        return Verdict(GovDecision.TERMINATE, "stop-plugin", self.text, client_text=True)


class _AskedNothing(_Ceiling):
    """The same ceiling that does not say its reason is for the client: the verdict is what says it, not the hook."""

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        return GovDecision.TERMINATE, "stop-plugin", self.text


def _terminate(plugin: Any) -> Any:
    instance = RuntimeInstance.from_parts(
        config=KernelConfig(egress_governance_plugin=plugin), enable_observability=True
    )
    trace = instance.run_user_text("hello")
    (error,) = [err for err in trace.boundary_errors if err.code == "GOV_TERMINATE"]
    return error, instance


def test_a_terminate_by_a_ceiling_carries_its_refusal_and_the_plugin_name() -> None:
    error, _ = _terminate(_Ceiling())
    assert error.message == "ceiling reached: 3 of 3 calls used"
    assert error.policy_name == "stop-plugin"


def test_a_ceiling_that_does_not_mark_its_verdict_keeps_its_reason_out_of_the_client_message() -> None:
    error, _ = _terminate(_AskedNothing())
    assert error.message == ""


def test_a_terminate_by_any_other_plugin_keeps_its_reason_out_of_the_client_message_but_in_the_event() -> None:
    """Kills: a plugin's private reason (a policy rule, a path) reaching the client."""
    error, instance = _terminate(_Stop())
    assert error.message == ""
    assert error.policy_name == "stop-plugin"
    reasons = [(event.payload or {}).get("reason") for event in instance.driver.observability.events]
    assert "ceiling reached: 3 of 3 calls used" in reasons


def test_a_reset_keeps_what_the_user_kept_and_drops_the_steer() -> None:
    ctx = AutoCtxAssembler()
    ctx.injected_context.append("[role] manifest")
    ctx.capture_baseline()
    ctx.keep_context("[skill] kept")
    ctx.complete(RequestCtxAssembly(collect_id="1", operator_context="steer: now"))
    assert ctx.injected_context == ["[role] manifest", "[skill] kept", "steer: now"]
    ctx.reset_conversation()
    assert ctx.injected_context == ["[role] manifest", "[skill] kept"]
    assert ctx.steer_context == [] and ctx.kept_context == ["[skill] kept"]
