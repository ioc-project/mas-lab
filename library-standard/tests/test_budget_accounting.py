#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.budget`` through the real engine, with runs that stop by assertion when a ceiling does not hold.

``test_budget_characterization.py`` holds the same scenarios with a model that asks for tools for ever: on code
that lets a refused call through they never end. Here the model gives up after ``RUNAWAY`` calls and says so, so
a broken ceiling is a failed assertion, not a hung test. The counts are read from the accounting map.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.edge.gov_chain import GovernancePluginChain, admission_refusal
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec
from mas.runtime.state.accounting import ACCOUNTING_MAP, SEEN_WINDOW, Accounting
from test_budget_characterization import LLM_REFUSAL, TOOL_REFUSAL, _Llm, _Run, _Tools

RUNAWAY = 40  # more provider calls than any scenario below needs


class _Bounded(_Llm):
    """``_Llm`` that stops asking for tools after ``RUNAWAY`` calls and records that it had to."""

    runaway = False

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:
        if self.calls >= RUNAWAY:
            self.runaway = True
            return {"role": "assistant", "content": "runaway", "finish_reason": "stop"}
        return await super().achat_completion(**kwargs)


@pytest.fixture(autouse=True)
def _quiet() -> Any:
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def _accounting(run: _Run) -> Accounting:
    owned = run.config.state.owned(ACCOUNTING_MAP)
    assert isinstance(owned, Accounting)
    return owned


def test_a_tool_ceiling_refuses_every_later_turn_and_counts_only_what_ran() -> None:
    """Kills: a refused call counted anyway; the engine's refusal of a tool call removed."""
    llm = _Bounded(tools_per_reply=1)
    run = _Run({"max_tool_calls": 1}, llm=llm, tools=_Tools())
    answers = [run.turn(f"t{i}") for i in range(3)]
    assert not llm.runaway
    assert answers == [[TOOL_REFUSAL]] * 3
    assert run.tools.runs == 1
    assert _accounting(run).count("TOOL_CALL") == 1


def test_a_batch_of_tool_calls_is_cut_at_the_ceiling_and_the_refused_are_not_counted() -> None:
    llm = _Bounded(tools_per_reply=3)
    run = _Run({"max_tool_calls": 2}, llm=llm, tools=_Tools())
    assert run.turn() == [TOOL_REFUSAL]
    assert not llm.runaway
    assert run.tools.runs == 2
    assert _accounting(run).count("TOOL_CALL") == 2


def test_a_batch_larger_than_the_id_window_runs_in_full() -> None:
    """Kills: ids pruned while a batch is in flight (the first calls refused as if they were new)."""
    size = cap = 2 * SEEN_WINDOW + 88
    llm = _Bounded(tools_per_reply=size)
    llm.calls = RUNAWAY - 1  # the second reply of the loop is the runaway one: one batch only
    run = _Run({"max_tool_calls": cap}, llm=llm, tools=_Tools())
    run.turn()
    assert run.tools.runs == size
    assert _accounting(run).count("TOOL_CALL") == size


def test_a_truncated_answer_retried_by_the_engine_counts_against_the_ceiling() -> None:
    """Kills: a retry after a truncated answer that is not checked or not counted (6 provider calls, not 4)."""

    class _Truncated(_Llm):
        async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
            self.calls += 1
            return {
                "role": "assistant",
                "content": "cut",
                "finish_reason": "length",
                "usage": {"completion_tokens": 10},
            }

    spec = {"budget": {"max_llm_calls": 4}}
    llm = _Truncated()
    engine = LiveLlmEngine(
        manifest={"metadata": {"name": "a"}, "spec": spec},
        llm_provider=llm,
        use_cache=False,
        model="stub",
        llm_proxy={
            "generation": {
                "on_truncation": {"action": "escalate", "retries": 5, "factor": 2},
                "max_output_tokens": 100000,
                "context_window": 200000,
            }
        },
    )
    config = build_kernel_config(parse_gov_spec(None), agent_spec=spec)
    instance = RuntimeInstance.from_parts(config=config, engine=engine, enable_observability=False)
    answers = [[str(getattr(c, "content", c)) for c in instance.run_user_text("go").client_responses] for _ in range(3)]
    assert llm.calls == 4
    assert answers[0] == ["cut"] and answers[1:] == [[LLM_REFUSAL]] * 2
    accounting = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(accounting, Accounting) and accounting.count("LLM_CALL") == 4


def test_calls_keep_being_counted_after_a_reset() -> None:
    """Kills: a /reset that rewinds the id allocator but not the ids already counted (the ceiling stops holding)."""
    run = _Run({"max_llm_calls": 4})
    run.instance.capture_session_baseline()
    answers = [run.turn(f"t{i}") for i in range(3)]
    run.instance.reset_session()
    answers += [run.turn(f"u{i}") for i in range(3)]
    assert run.llm.calls == 4
    assert answers == [["ok"]] * 4 + [[LLM_REFUSAL]] * 2
    assert _accounting(run).count("LLM_CALL") == 4


def test_the_count_of_an_operation_is_not_the_count_of_another() -> None:
    """Kills: ``count`` that ignores the operation, so tool calls eat the LLM ceiling and the reverse."""
    llm = _Bounded(tools_per_reply=2)
    run = _Run({"max_llm_calls": 2, "max_tool_calls": 9}, llm=llm, tools=_Tools())
    run.turn()
    accounting = _accounting(run)
    assert not llm.runaway
    assert (accounting.count("LLM_CALL"), accounting.count("TOOL_CALL")) == (2, 4)
    assert (accounting.count("LLM_CALL", agent=run.config.agent_id), accounting.count("TOOL_CALL", agent="")) == (2, 4)


def test_with_governance_off_a_budget_plugin_in_the_chain_is_not_asked() -> None:
    """Kills: admission asked of the governance chain with governance off (the plugins are off)."""
    chain = GovernancePluginChain([BudgetPlugin(max_llm_calls=0)])
    on = KernelConfig(egress_governance_plugin=chain)
    off = replace(on, enable_governance=False)
    assert admission_refusal(on, "LLM_CALL", 1) == "budget exceeded: 0 of 0 LLM calls used"
    assert admission_refusal(off, "LLM_CALL", 1) is None
