#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The budget plugin's token and cost ceilings: usage is read from what the model calls reported."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.runtime.boundary.gov.plugin import evaluate_egress_at_chokepoint
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting, record_usage
from test_budget_characterization import _Llm, _Run

PRICING = {"input_per_million_tokens": 1_000_000.0, "output_per_million_tokens": 2_000_000.0}


def _accounting(config: KernelConfig) -> Accounting:
    owned = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(owned, Accounting)
    return owned


def _decide(plugin: BudgetPlugin, cid: int, config: KernelConfig, op: str = "LLM_CALL") -> tuple[GovDecision, str]:
    verdict = evaluate_egress_at_chokepoint(
        EgressIntentView(op=op, destructive=False, correlation_id=cid), config=config, plugin=plugin
    )
    return verdict[0], verdict[2]


def test_tokens_are_summed_from_reported_usage() -> None:
    config = KernelConfig()
    record_usage(config, {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
    record_usage(config, {"prompt_tokens": 1, "completion_tokens": 2})  # total derived
    record_usage(config, {})
    record_usage(config, None)
    accounting = _accounting(config)
    assert accounting.used("total_tokens") == 18
    assert accounting.used("prompt_tokens") == 11


def test_token_ceiling_refuses_the_next_llm_call_only() -> None:
    config = KernelConfig()
    plugin = BudgetPlugin(max_tokens=100)
    assert _decide(plugin, 1, config)[0] is GovDecision.ALLOW
    record_usage(config, {"total_tokens": 99})
    assert _decide(plugin, 2, config)[0] is GovDecision.ALLOW
    record_usage(config, {"total_tokens": 1})
    decision, reason = _decide(plugin, 3, config)
    assert decision is GovDecision.TERMINATE
    assert reason == "budget exceeded: 100 of 100 tokens used"
    assert _decide(plugin, 4, config, op="TOOL_CALL")[0] is GovDecision.ALLOW


def test_cost_ceiling_uses_the_price_the_engine_reported() -> None:
    config = KernelConfig()
    plugin = BudgetPlugin(max_cost_usd=3.0)
    record_usage(config, {"prompt_tokens": 1, "completion_tokens": 1}, PRICING)  # 1 + 2 = 3 dollars
    assert _accounting(config).used("cost_usd") == pytest.approx(3.0)
    decision, reason = _decide(plugin, 1, config)
    assert decision is GovDecision.TERMINATE
    assert reason == "budget exceeded: $3.0000 of $3.0000 used"


def test_cost_ceiling_with_no_price_says_so_instead_of_passing_silently() -> None:
    config = KernelConfig()
    plugin = BudgetPlugin(max_cost_usd=10.0)
    record_usage(config, {"prompt_tokens": 5, "completion_tokens": 5})
    decision, reason = _decide(plugin, 1, config)
    assert decision is GovDecision.TERMINATE
    assert "no known price" in reason
    # Without a cost ceiling the same usage is no problem.
    assert _decide(BudgetPlugin(max_tokens=1000), 1, config)[0] is GovDecision.ALLOW


def test_no_limit_by_default_and_the_reason_holds_no_arguments() -> None:
    config = KernelConfig()
    record_usage(config, {"total_tokens": 10**9})
    assert _decide(BudgetPlugin(), 1, config)[0] is GovDecision.ALLOW
    _, reason = _decide(BudgetPlugin(max_tokens=1), 2, config)
    assert reason == "budget exceeded: 1000000000 of 1 tokens used"


@pytest.mark.parametrize("bad", [-1, "x", True])
def test_a_bad_limit_is_refused_at_load(bad: Any) -> None:
    with pytest.raises(ValueError):
        BudgetPlugin(max_tokens=bad)
    with pytest.raises(ValueError):
        BudgetPlugin(max_cost_usd=bad)


class _UsageLlm(_Llm):
    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        message = await super().achat_completion(**kwargs)
        message["usage"] = {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}
        return message


@pytest.fixture(autouse=True)
def _quiet() -> Any:
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def test_a_real_run_stops_after_the_turn_that_crosses_the_token_ceiling() -> None:
    llm = _UsageLlm()
    run = _Run({}, llm=llm, plugin=BudgetPlugin(max_tokens=25))
    for i in range(3):
        run.turn(f"t{i}")
    assert _accounting(run.config).used("total_tokens") == 30
    assert llm.calls == 3
    run.turn("t3")
    assert llm.calls == 3  # the fourth call never reached the provider
    assert _accounting(run.config).used("total_tokens") == 30


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _timed(clock: _Clock, **kwargs: Any) -> BudgetPlugin:
    plugin = BudgetPlugin(**kwargs)
    plugin._clock = clock
    plugin._started = clock()
    return plugin


def test_the_session_time_limit_refuses_every_call_after_it_with_a_typed_reason() -> None:
    clock = _Clock()
    config = KernelConfig()
    plugin = _timed(clock, max_session_s=60)
    clock.now += 59.9
    assert _decide(plugin, 1, config)[0] is GovDecision.ALLOW
    clock.now += 0.1
    for cid, op in ((2, "LLM_CALL"), (3, "TOOL_CALL")):
        decision, reason = _decide(plugin, cid, config, op=op)
        assert decision is GovDecision.TERMINATE
        assert reason == "session-limit:time: the session reached its time limit of 60 s"
    assert _decide(plugin, 4, config, op="MEMORY_OP")[0] is GovDecision.ALLOW


def test_no_session_limit_unless_the_spec_sets_one() -> None:
    clock = _Clock()
    plugin = _timed(clock, max_llm_calls=5)
    clock.now += 10**9
    assert _decide(plugin, 1, KernelConfig())[0] is GovDecision.ALLOW


def test_a_session_limit_in_respond_mode_answers_instead_of_ending_the_run() -> None:
    clock = _Clock()
    config = KernelConfig()
    plugin = _timed(clock, max_session_s=1, on_exceeded="respond")
    clock.now += 2
    assert plugin.admission_refusal("LLM_CALL", None, config=config) == "Budget exceeded: session time limit reached."


@pytest.mark.parametrize("bad", [-1, "x", True, float("nan")])
def test_a_bad_session_limit_is_refused_at_load(bad: Any) -> None:
    with pytest.raises(ValueError):
        BudgetPlugin(max_session_s=bad)


def test_a_real_run_is_ended_by_the_session_limit() -> None:
    clock = _Clock()
    llm = _Llm()
    run = _Run({}, llm=llm, plugin=_timed(clock, max_session_s=30))
    run.turn("first")
    assert llm.calls == 1
    clock.now += 31
    run.turn("second")
    assert llm.calls == 1  # the provider is not called again


def test_usage_survives_a_checkpoint_round_trip() -> None:
    from mas.runtime.state.codec import encode_state, restore_state

    config = KernelConfig(agent_id="a")
    record_usage(config, {"prompt_tokens": 3, "completion_tokens": 4}, PRICING)
    payload = encode_state(_accounting(config))
    fresh = KernelConfig(agent_id="a")
    restore_state(_accounting(fresh), payload, in_process=False)
    assert _accounting(fresh).usage == _accounting(config).usage
    assert _accounting(fresh).usage[("a", "total_tokens")] == 7
