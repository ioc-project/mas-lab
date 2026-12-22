#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one thing the kernel asks about governance: a judge.

Not a plugin kind. The kernel gives a command (judge this call, judge this return, check this human answer) and takes
a value back; what stands behind the judge is the chain of governance plugins of the spec, run by
``driver/executors/gov.py:PluginChainJudge``. A judge that cannot answer raises, and the kernel fails closed
(``gov_error``); it never answers ALLOW for what it did not judge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from mas.runtime.contracts.governance import EgressIntentView, IngressGovDecision, IngressIntentView
    from mas.runtime.kernel.coupling import GovDecision


class Verdict(tuple):
    """``(decision, policy_name, reason)``, a tuple of three that also says who may read the reason.

    ``client_text`` is True when the reason is a ceiling's refusal that the client is told (a spent budget says so); the
    reason of any other verdict stays in the governance event, and the client is told nothing of it.
    """

    client_text: bool

    def __new__(cls, decision: GovDecision, policy_name: str, reason: str, *, client_text: bool = False) -> Verdict:
        self = super().__new__(cls, (decision, policy_name, reason))
        self.client_text = client_text
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        return (_rebuilt, (*self, self.client_text))


def _rebuilt(decision: GovDecision, policy_name: str, reason: str, client_text: bool) -> Verdict:
    return Verdict(decision, policy_name, reason, client_text=client_text)


@runtime_checkable
class GovernanceJudge(Protocol):
    """What the kernel asks of governance."""

    def judge_egress(self, view: EgressIntentView, *, hitl_approved: bool) -> tuple[GovDecision, str, str]:
        """The verdict on one call that is about to leave. ``hitl_approved``: a human approved this very call, which
        turns a HITL hold into ALLOW and nothing else."""
        ...

    def judge_ingress(self, view: IngressIntentView, *, skip_hitl: bool) -> IngressGovDecision:
        """The verdict on one engine return. ``skip_hitl``: a result hold was already answered this turn."""
        ...

    def check_hitl_answer(self, request: Any, resolve: Any) -> tuple[GovDecision, str, str] | None:
        """A refusal ``(decision, policy_name, reason)`` of a human ALLOW, or ``None`` when it stands."""
        ...

    def admission_refusal(self, op: str, cid: int | None, *, internal: bool = False) -> str | None:
        """The reason one more call is over a ceiling, or ``None``. Only the ceilings are asked."""
        ...
