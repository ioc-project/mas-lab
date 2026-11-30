#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A human hold on one call of a parallel batch: the pattern waits for the held call's answer."""

from __future__ import annotations

import pytest
from dp_kernel_driver import driver
from mas.library.standard.plugins.design_patterns.parallel import DeterministicParallelPlugin
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import HitlResolve

PEERS = ["a", "b", "c"]


class _Hold:
    def __init__(self, agent: str) -> None:
        self.agent = agent

    def evaluate_egress(self, intent, *, config):  # noqa: ARG002
        if intent.op == "TOOL_CALL" and intent.tool_name.endswith("_" + self.agent):
            return GovDecision.HITL, "hitl", "ask"
        return GovDecision.ALLOW, "allow", "ok"


def _resolve(d, choice) -> None:
    d.feed(HitlResolve(request_id=next(iter(d.kernel.q.hitl_holds)), resolution=choice))


def _answer_all(d, skip: str | None = None) -> None:
    while d.open:
        agent = d.open[0].agent
        d.reply(agent, agent.upper())


@pytest.mark.parametrize("held", PEERS)
@pytest.mark.parametrize("restore", [False, True])
def test_an_allowed_hold_runs_the_call_and_the_pattern_waits_for_every_answer(held: str, restore: bool) -> None:
    # Kills: the pattern merging the replies that came while a call was held (the turn ending without the held
    # call's answer, or the queued calls never sent).
    d = driver(DeterministicParallelPlugin, PEERS, egress_governance_plugin=_Hold(held))
    d.start("q")
    for call in list(d.open):
        d.reply(call.agent, call.agent.upper())
    assert d.answer is None  # one call is held, the others queued or answered: not done
    if restore:
        d = d.restored()
    _resolve(d, HitlResolveChoice.ALLOW)
    _answer_all(d)
    assert d.answer == "=== a ===\nA\n\n=== b ===\nB\n\n=== c ===\nC"


@pytest.mark.parametrize("held", PEERS)
def test_a_skipped_hold_is_a_refusal_of_that_agent_only(held: str) -> None:
    d = driver(DeterministicParallelPlugin, PEERS, egress_governance_plugin=_Hold(held))
    d.start("q")
    for call in list(d.open):
        d.reply(call.agent, call.agent.upper())
    _resolve(d, HitlResolveChoice.SKIP)
    _answer_all(d)
    heads = [f"=== {p} (refusal) ===" if p == held else f"=== {p} ===" for p in PEERS]
    assert d.answer is not None and all(h in d.answer for h in heads)
    assert d.model_calls == 0


@pytest.mark.parametrize("held", PEERS)
def test_a_blocked_hold_ends_the_turn_with_the_operators_denial(held: str) -> None:
    d = driver(DeterministicParallelPlugin, PEERS, egress_governance_plugin=_Hold(held))
    d.start("q")
    for call in list(d.open):
        d.reply(call.agent, call.agent.upper())
    _resolve(d, HitlResolveChoice.BLOCK)
    assert d.answer == f"Operator blocked tool 'delegate_to_{held}' via HITL."
    assert not d.open
