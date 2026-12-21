#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The kernel counts what a run makes; a ceiling is asked, never counted, by the plugin that holds it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.doors import engine_summary_call
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.edge.gov_chain import GovernancePluginChain, admit_internal_llm, evaluate_egress_at_chokepoint
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.egress import InvokeEngineIo
from mas.runtime.state.accounting import ACCOUNTING_MAP, SEEN_WINDOW, Accounting


def _accounting(config: KernelConfig) -> Accounting:
    owned = config.state.owned(ACCOUNTING_MAP)
    assert isinstance(owned, Accounting)
    return owned


def _judge(config: KernelConfig, op: str, cid: int, plugin: object | None = None) -> GovDecision:
    intent = EgressIntentView(op=op, destructive=False, correlation_id=cid)
    return evaluate_egress_at_chokepoint(intent, config=config, plugin=plugin)[0]


class _Says:
    def __init__(self, decision: GovDecision) -> None:
        self.decision = decision

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        return self.decision, "says", "because"


@pytest.mark.parametrize(
    ("decision", "counted"),
    [
        (GovDecision.ALLOW, 1),
        (GovDecision.LOG, 1),
        (GovDecision.MODIFY, 1),
        (GovDecision.HITL, 0),
        (GovDecision.RETRY, 0),
        (GovDecision.BLOCK, 0),
        (GovDecision.SKIP, 0),
        (GovDecision.TERMINATE, 0),
        (GovDecision.BLACKLIST, 0),
    ],
)
def test_only_a_call_that_will_run_is_counted(decision: GovDecision, counted: int) -> None:
    config = KernelConfig()
    _judge(config, "TOOL_CALL", 1, plugin=_Says(decision))
    assert _accounting(config).count("TOOL_CALL") == counted


def test_a_call_judged_again_under_its_id_is_counted_once() -> None:
    config = KernelConfig()
    for _ in range(3):
        _judge(config, "LLM_CALL", 7)
    assert _accounting(config).count("LLM_CALL") == 1


def test_the_ids_of_a_turn_are_all_kept_and_only_the_latest_survive_into_the_next() -> None:
    """Kills: a prune while calls are in flight (a batch counted twice) and a window that keeps too little."""
    config = KernelConfig()
    total = 10 * SEEN_WINDOW
    for cid in range(1, total):
        _judge(config, "LLM_CALL", cid)
    accounting = _accounting(config)
    assert len(accounting.seen) == total - 1  # nothing is dropped during the turn
    _judge(config, "LLM_CALL", 1)  # the first call of a long batch judged again: not counted twice
    assert accounting.count("LLM_CALL") == total - 1
    accounting.start_turn()
    assert len(accounting.seen) == SEEN_WINDOW  # bounded between turns
    assert ("LLM_CALL", total - SEEN_WINDOW) in accounting.seen  # the window's edge is kept
    assert ("LLM_CALL", total - 1 - SEEN_WINDOW) not in accounting.seen
    _judge(config, "LLM_CALL", total - 100)  # a call this close to the latest is still told apart
    assert accounting.count("LLM_CALL") == total - 1
    assert len(accounting.seen) <= 300  # and the memory stays bounded whatever the window is set to


def test_ids_the_allocator_gives_out_again_are_forgotten_and_the_count_is_kept() -> None:
    """Kills: a rewind of the allocator that leaves its ids marked as counted (calls stop being counted)."""
    config = KernelConfig()
    for cid in (1, 2, 3):
        _judge(config, "LLM_CALL", cid)
    accounting = _accounting(config)
    accounting.rewind(1)
    assert accounting.seen == {("LLM_CALL", 1)}
    _judge(config, "LLM_CALL", 2)  # the id comes back for another call
    assert accounting.count("LLM_CALL") == 4


def test_an_id_that_is_not_the_kernels_is_always_counted_and_never_kept() -> None:
    config = KernelConfig()
    for cid in (0, 0, -3):
        _judge(config, "TOOL_CALL", cid)
    accounting = _accounting(config)
    assert accounting.count("TOOL_CALL") == 3 and not accounting.seen


class _Over:
    """A ceiling that is always reached."""

    def __init__(self, text: str = "over the ceiling") -> None:
        self.text = text

    def admission_refusal(self, op: str, cid: int | None, *, config: Any, internal: bool = False) -> str | None:  # noqa: ARG002
        return self.text


@pytest.mark.parametrize("governance", [True, False])
def test_a_call_over_a_ceiling_is_not_counted(governance: bool) -> None:
    config = KernelConfig(admission_plugins=(_Over(),), enable_governance=governance)
    llm = _Llm()
    engine = LiveLlmEngine(llm_provider=llm, use_cache=False, model="stub")
    instance = RuntimeInstance.from_parts(config=config, engine=engine, enable_observability=False)
    instance.run_user_text("go")
    assert _accounting(config).count("LLM_CALL") == 0
    assert llm.calls == 0


def test_a_ceiling_is_refused_at_construction_by_an_engine_that_cannot_enforce_it() -> None:
    """Kills: a ceiling that silently does nothing because the engine is not the live one."""
    config = KernelConfig(admission_plugins=(_Over(),))
    with pytest.raises(ValueError, match="cannot enforce"):
        RuntimeInstance.from_parts(config=config, enable_observability=False)


class _Subclassed(LiveLlmEngine):
    pass


class _Declaring:
    """An engine that says it enforces a budget gets the registry the kernel counts on."""

    capabilities = frozenset({"budget"})
    kernel_config = None


@pytest.mark.parametrize("engine_class", [LiveLlmEngine, _Subclassed])
def test_a_subclassed_engine_still_enforces_the_ceiling(engine_class: type) -> None:
    """Kills: the respond-mode ceiling lost (fail open) when the live engine is subclassed."""
    config = KernelConfig(admission_plugins=(_Over("stop here"),))
    llm = _Llm()
    live = engine_class(llm_provider=llm, use_cache=False, model="stub")
    RuntimeInstance.from_parts(config=config, engine=live, enable_observability=False)
    assert live.kernel_config is config


def test_the_budget_belongs_to_the_engine_that_declares_it() -> None:
    """Kills: an engine that does not declare `budget` silently handed a ceiling it does not enforce."""
    config = KernelConfig(admission_plugins=(_Over("stop here"),))
    declaring = _Declaring()
    RuntimeInstance.from_parts(config=config, engine=declaring, enable_observability=False)
    assert declaring.kernel_config is config
    with pytest.raises(ValueError, match="cannot enforce"):
        RuntimeInstance.from_parts(config=config, engine=SimpleNamespace(), enable_observability=False)


@pytest.mark.parametrize("governance", [True, False])
def test_a_call_is_counted_with_governance_off_too(governance: bool) -> None:
    config = KernelConfig(enable_governance=governance)
    instance = RuntimeInstance.from_parts(config=config, enable_observability=False)
    instance.run_user_text("go")
    assert _accounting(config).count("LLM_CALL") == 1


class _BlockLlm:
    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        return GovDecision.BLOCK, "block", "no model"


def test_an_internal_llm_call_is_counted_every_time_and_the_chain_is_not_run() -> None:
    config = KernelConfig(egress_governance_plugin=GovernancePluginChain([_BlockLlm()]))
    assert admit_internal_llm(config) is None
    assert admit_internal_llm(config) is None
    assert _accounting(config).count("LLM_CALL") == 2


def test_an_internal_llm_call_is_refused_by_a_ceiling_and_not_counted() -> None:
    config = KernelConfig(admission_plugins=(_Over("no more"),))
    assert admit_internal_llm(config) == "no more"
    assert _accounting(config).count("LLM_CALL") == 0


def test_an_internal_llm_call_is_counted_after_a_load() -> None:
    first = KernelConfig()
    admit_internal_llm(first)
    admit_internal_llm(first)
    saved = first.state.snapshot()
    second = KernelConfig()
    second.state.restore(saved, in_process=False)
    admit_internal_llm(second)
    assert _accounting(second).count("LLM_CALL") == 3


class _Llm:
    kind = "openai"

    def __init__(self) -> None:
        self.calls = 0

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        self.calls += 1
        return {"role": "assistant", "content": "ok", "finish_reason": "stop"}


def _engine(config: KernelConfig) -> tuple[LiveLlmEngine, _Llm]:
    llm = _Llm()
    engine = LiveLlmEngine(llm_provider=llm, use_cache=False, model="stub")
    RuntimeInstance.from_parts(config=config, engine=engine, enable_observability=False)
    return engine, llm


def test_the_engine_answers_a_call_over_a_ceiling_with_the_ceilings_text() -> None:
    engine, llm = _engine(KernelConfig(admission_plugins=(_Over("stop here"),)))
    returned = asyncio.run(engine.ainvoke(InvokeEngineIo(correlation_id=9, op="LLM_CALL")))
    assert (returned.response_kind, returned.next_step, returned.text) == ("ERROR", "STOP", "stop here")
    assert llm.calls == 0


def test_the_summarizer_is_refused_by_a_ceiling_and_says_why() -> None:
    engine, llm = _engine(KernelConfig(admission_plugins=(_Over("stop here"),)))
    with pytest.raises(RuntimeError) as refused:
        asyncio.run(engine_summary_call(engine)([{"role": "user", "content": "x"}]))
    assert str(refused.value) == "history summarizer: stop here"
    assert llm.calls == 0


def test_the_engine_counts_a_summarizer_call_on_the_kernels_registry() -> None:
    config = KernelConfig()
    engine, llm = _engine(config)
    asyncio.run(engine_summary_call(engine)([{"role": "user", "content": "x"}]))
    assert llm.calls == 1
    assert _accounting(config).count("LLM_CALL") == 1


def test_a_refused_summary_never_reaches_the_engine_which_asks_no_ceiling_of_its_own() -> None:
    engine, llm = _engine(KernelConfig(admission_plugins=(_Over("stop here"),)))
    # the engine's own method has no check: only the host's door admits
    assert asyncio.run(engine.asummarize_messages([{"role": "user", "content": "x"}])) == "ok"
    assert llm.calls == 1
    with pytest.raises(RuntimeError, match="history summarizer: stop here"):
        asyncio.run(engine_summary_call(engine)([{"role": "user", "content": "x"}]))
    assert llm.calls == 1
