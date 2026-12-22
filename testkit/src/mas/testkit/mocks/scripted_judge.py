#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A governance judge that answers from a script, for a test of the kernel that needs a verdict and no plugin.

``ScriptedJudge(egress=[...], ingress=[...])`` answers the calls it is asked in order (the last answer repeats), and
records what it was asked. ``KernelConfig(executors=judge.executors())`` puts it in the place of the judge of the
kernel: the kernel asks it, and applies what it says.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mas.runtime.contracts.governance import IngressGovDecision
from mas.runtime.contracts.governance_judge import Verdict
from mas.runtime.edge.bus import JudgeEgress, JudgeIngress, VerifyHitl
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.governance import GovernanceAction

_ALLOW = Verdict(GovDecision.ALLOW, "scripted", "the script allows it")


class ScriptedJudge:
    """The judge of a script: ``egress`` verdicts, ``ingress`` decisions, one refusal of approvals at most."""

    def __init__(
        self,
        egress: Sequence[tuple[GovDecision, str, str] | GovDecision] = (),
        ingress: Sequence[IngressGovDecision | GovernanceAction] = (),
        *,
        refuses_approvals: tuple[GovDecision, str, str] | None = None,
        ceiling: str | None = None,
    ) -> None:
        self._egress = [self._verdict(v) for v in egress]
        self._ingress = [self._decision(d) for d in ingress]
        self._refusal = refuses_approvals
        self._ceiling = ceiling
        self.egress_asked: list[Any] = []
        self.ingress_asked: list[Any] = []

    @staticmethod
    def _verdict(item: Any) -> Any:
        if isinstance(item, GovDecision):
            return Verdict(item, "scripted", f"the script says {item.value}")
        return item

    @staticmethod
    def _decision(item: Any) -> IngressGovDecision:
        if isinstance(item, GovernanceAction):
            return IngressGovDecision(action=item, message=f"the script says {item.value}")
        return item

    def judge_egress(self, view: Any, *, hitl_approved: bool) -> Any:  # noqa: ARG002
        self.egress_asked.append(view)
        return self._egress[min(len(self.egress_asked), len(self._egress)) - 1] if self._egress else _ALLOW

    def judge_ingress(self, view: Any, *, skip_hitl: bool) -> IngressGovDecision:  # noqa: ARG002
        self.ingress_asked.append(view)
        if not self._ingress:
            return IngressGovDecision(action=GovernanceAction.ALLOW, message="the script allows it")
        return self._ingress[min(len(self.ingress_asked), len(self._ingress)) - 1]

    def check_hitl_answer(self, request: Any, resolve: Any) -> Any:  # noqa: ARG002
        return self._refusal

    def admission_refusal(self, op: str, cid: int | None, *, internal: bool = False) -> str | None:  # noqa: ARG002
        return self._ceiling

    def executors(self) -> dict[type, Any]:
        """For ``KernelConfig(executors=...)``: the commands of the kernel that this judge answers."""
        return {
            JudgeEgress: lambda c, _cfg: self.judge_egress(c.view, hitl_approved=c.hitl_override),
            JudgeIngress: lambda c, _cfg: self.judge_ingress(c.view, skip_hitl=c.skip_hitl),
            VerifyHitl: lambda c, _cfg: self.check_hitl_answer(c.request, c.event),
        }
