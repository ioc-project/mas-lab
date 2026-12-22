#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""E-GOV: the governance plugin is told each message and each command, read-only, by ``on_transition(GovTransition)``
(narrowed by ``transition_filters()``: any match is enough, none means everything). The call is synchronous, since a
later
``evaluate_egress`` may depend on what an earlier observer kept. An observer that raises must not fail open: governance
moves to ERROR and the feed ends with a ``GOV_PLUGIN_ERROR`` boundary error.

``PluginChainJudge`` is the governance judge of a kernel configuration: it asks the chains of
:mod:`mas.runtime.edge.gov_chain`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from mas.runtime.contracts.governance import (
    EgressDecision,
    EgressIntentView,
    IngressGovDecision,
    IngressIntentView,
)
from mas.runtime.contracts.hooks import hook as plugin_hook
from mas.runtime.driver.loop import Tap
from mas.runtime.driver.world import DriverTrace, World
from mas.runtime.edge import gov_chain
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.schema.egress import EmitHitlRequest, RaiseBoundaryError
from mas.runtime.schema.ingress import HitlResolve


def notify(world: World, hook: Literal["ingress", "egress"], symbol: Any) -> RaiseBoundaryError | None:
    from mas.runtime.contracts.governance import build_gov_transition
    from mas.runtime.kernel.egress_gate import fail_governance

    kernel = world.kernel
    gov = getattr(getattr(kernel, "config", None), "egress_governance_plugin", None)
    on_transition = plugin_hook(gov, "governance", "on_transition")
    if on_transition is None:
        return None
    try:
        transition = build_gov_transition(
            hook,
            symbol,
            q=kernel.q,
            agent_id=world.agent_id,
            session_id=world.session_id,
            task_id=world.task_id,
            agent_spec=getattr(kernel.config, "agent_spec", None),
        )
        get_filters = plugin_hook(gov, "governance", "transition_filters")
        filters = get_filters() if get_filters else None
        if not (filters and not any(f.matches(transition) for f in filters)):
            on_transition(transition)
    except Exception as exc:
        return fail_governance(kernel.q, exc)
    return None


class Gov(Tap):
    name = "E-GOV"

    def before(self, world: World, trace: DriverTrace, msg: Any) -> RaiseBoundaryError | None:
        return notify(world, "ingress", msg)

    def after(self, world: World, trace: DriverTrace, msg: Any, commands: Sequence[Any]) -> RaiseBoundaryError | None:
        return next((err for sym in commands if (err := notify(world, "egress", sym)) is not None), None)


class PluginChainJudge:
    """The :class:`~mas.runtime.contracts.governance_judge.GovernanceJudge` of a kernel configuration: the egress chain,
    the ingress chain and the ceilings its plugins hold. With no plugin it allows."""

    def __init__(self, config: KernelConfig) -> None:
        self._config = config

    def judge_egress(self, view: EgressIntentView, *, hitl_approved: bool) -> EgressDecision:
        return gov_chain.evaluate_egress_at_chokepoint(view, config=self._config, hitl_gov_override=hitl_approved)

    def judge_ingress(self, view: IngressIntentView, *, skip_hitl: bool) -> IngressGovDecision:
        return gov_chain.evaluate_ingress_chain(view, config=self._config, skip_hitl=skip_hitl)

    def check_hitl_answer(self, request: EmitHitlRequest, resolve: HitlResolve) -> EgressDecision | None:
        return gov_chain.verify_hitl_resolve(self._config.egress_governance_plugin, request, resolve)

    def admission_refusal(self, op: str, cid: int | None, *, internal: bool = False) -> str | None:
        return gov_chain.admission_refusal(self._config, op, cid, internal=internal)
