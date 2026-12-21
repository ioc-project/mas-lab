#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""M_gov envelope δ — governance telemetry and state on authorize/validate symbols.

Policy evaluation runs in ``kernel.envelope`` (``_evaluate_egress`` /
``_evaluate_ingress``) *before* ``composer.step(GOVERNANCE_*)``. This machine
records ``gov_state`` transitions and emits ``governance.decision`` events;
``pass`` on authorize/validate symbols is intentional — decisions are on
``EnvelopeContext.gov_decision`` when ``GOV_*_END`` runs.
"""

from __future__ import annotations

from dataclasses import dataclass

from mas.runtime.kernel.envelope import EnvelopeContext
from mas.runtime.schema.envelope import EnvelopeSymbol


@dataclass
class GovEnvelopeMachine:
    """M_gov — local state transitions + governance.decision on authorize/validate σ."""

    machine_id: str = "M_gov"
    reacts = frozenset(
        {
            EnvelopeSymbol.GOV_AUTHORIZE_START,
            EnvelopeSymbol.GOV_AUTHORIZE_END,
            EnvelopeSymbol.GOV_VALIDATE_START,
            EnvelopeSymbol.GOV_VALIDATE_END,
        }
    )

    def step(self, symbol: EnvelopeSymbol, ctx: EnvelopeContext) -> None:
        q = ctx.q
        if symbol == EnvelopeSymbol.GOV_AUTHORIZE_START:
            if q.gov_state == "ERROR":
                return  # a failed governance stays failed, and is not asked about again this turn
            q.peer("authz_egress")
            self._record(ctx, hook="egress", checkpoint="before")
        elif symbol == EnvelopeSymbol.GOV_AUTHORIZE_END:
            self._record(ctx, hook="egress", checkpoint="after")
            q.peer("authorized", decision=ctx.gov_decision)
        elif symbol == EnvelopeSymbol.GOV_VALIDATE_START:
            # A human answer pending: closing another call's envelope must not clear it.
            q.peer("authz_ingress", held=bool(q.holds.by_id))
            self._record(ctx, hook="ingress", checkpoint="before")
        elif symbol == EnvelopeSymbol.GOV_VALIDATE_END:
            self._record(ctx, hook="ingress", checkpoint="after")
            q.peer("validated", held=bool(q.holds.by_id))

    def _record(self, ctx: EnvelopeContext, *, hook: str, checkpoint: str) -> None:
        obs = ctx.observability
        if obs is None:
            return
        from mas.runtime.schema.observability import ObsPhase

        obs_phase = ObsPhase.AUTHZ if hook == "egress" else ObsPhase.VALID
        if checkpoint == "after" and hook == "ingress":
            obs_phase = ObsPhase.VALID
        decision = ctx.gov_decision if checkpoint == "after" else ""
        reason = ctx.gov_reason if checkpoint == "after" else ""
        ev = ctx.ingress_event
        obs.record_governance_decision(
            hook=hook,
            phase=checkpoint,
            decision=decision,
            reason=reason,
            correlation_id=ctx.correlation_id,
            policy_name=ctx.policy_name or "kernel",
            obs_phase=obs_phase,
            op=ctx.scheduled_op,
            failure_class=getattr(ev, "failure_class", "") or "" if hook == "ingress" else "",
            failure_code=getattr(ev, "failure_code", "") or "" if hook == "ingress" else "",
            retry_attempts=getattr(ev, "retry_attempts", 0) or 0 if hook == "ingress" else 0,
        )
