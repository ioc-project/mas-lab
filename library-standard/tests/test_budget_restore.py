#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A ceiling keeps counting what a checkpoint saved: a load does not give the run its calls back."""

from __future__ import annotations

import json
from pathlib import Path

from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.library.standard.plugins.governance.budget import BudgetPlugin
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.edge.gov_chain import admit_internal_llm, evaluate_egress_at_chokepoint
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.session import ManifestRef, Session, SessionLineage


class _Store:
    USES = frozenset({"state.save", "state.restore"})

    def __init__(self) -> None:
        self.payload: dict | None = None

    def save(self, snapshot: dict, *, label: str = "") -> Path:  # noqa: ARG002
        self.payload = json.loads(json.dumps(snapshot))
        return Path("session.checkpoint.json")

    def load_payload(self, path: Path) -> dict:  # noqa: ARG002
        assert self.payload is not None
        return self.payload


def _llm(config: KernelConfig, cid: int) -> GovDecision:
    intent = EgressIntentView(op="LLM_CALL", destructive=False, correlation_id=cid)
    return evaluate_egress_at_chokepoint(intent, config=config)[0]


def _session(config: KernelConfig) -> Session:
    return Session(
        session_id="s1",
        instance=RuntimeInstance.from_parts(config=config, enable_observability=False),
        controller=type("C", (), {"_turn": 0, "agent_id": "agent", "restore_turn": lambda self, t: None})(),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s1"),
        manifest_ref=ManifestRef.from_content({"name": "agent", "spec": {}}),
    )


def test_a_load_in_a_new_session_refuses_the_call_after_the_saved_count() -> None:
    config = KernelConfig(egress_governance_plugin=BudgetPlugin(max_llm_calls=3))
    session = _session(config)
    assert _llm(config, 1) is GovDecision.ALLOW
    assert _llm(config, 2) is GovDecision.ALLOW
    store = _Store()
    session.checkpoint(store)
    fresh = KernelConfig(egress_governance_plugin=BudgetPlugin(max_llm_calls=3))
    RuntimeInstance.from_parts(config=fresh, enable_observability=False)
    fresh.state.restore(store.payload["maps"], in_process=False)
    assert _llm(fresh, 3) is GovDecision.ALLOW
    assert _llm(fresh, 4) is GovDecision.TERMINATE


def test_a_summarizer_call_after_a_load_is_counted_against_the_saved_count() -> None:
    config = KernelConfig(egress_governance_plugin=BudgetPlugin(max_llm_calls=3))
    session = _session(config)
    assert admit_internal_llm(config) is None
    assert admit_internal_llm(config) is None
    store = _Store()
    session.checkpoint(store)
    fresh = KernelConfig(egress_governance_plugin=BudgetPlugin(max_llm_calls=3))
    RuntimeInstance.from_parts(config=fresh, enable_observability=False)
    fresh.state.restore(store.payload["maps"], in_process=False)
    assert admit_internal_llm(fresh) is None
    assert admit_internal_llm(fresh) == "budget exceeded: 3 of 3 LLM calls used"


def test_an_in_process_backtrack_does_not_give_calls_back() -> None:
    config = KernelConfig(egress_governance_plugin=BudgetPlugin(max_llm_calls=2))
    session = _session(config)
    assert _llm(config, 1) is GovDecision.ALLOW
    store = _Store()
    session.checkpoint(store)
    assert _llm(config, 2) is GovDecision.ALLOW
    session.backtrack(store, steps=1)
    assert _llm(config, 2) is GovDecision.TERMINATE
