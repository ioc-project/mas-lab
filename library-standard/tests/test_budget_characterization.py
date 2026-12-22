#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What Agent ``spec.budget`` does, observed from the outside: provider calls, tool runs, client answers.

Every test builds the kernel config from ``spec.budget`` and runs a real ``LiveLlmEngine`` on a stub
provider through ``RuntimeInstance``. Nothing reads a counter, so the file does not depend on where the
counts live. It passes unchanged on the code that held the counts in the engine (v0.2.0 and the commit
before call accounting moved into the kernel) and on the code that holds them in the accounting map.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib.context.working_memory_registry import WorkingMemoryRegistry
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.doors import engine_summary_call
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.schema.hitl import HitlResolveChoice
from mas.runtime.schema.ingress import HitlResolve
from mas.runtime.session import ManifestRef, Session, SessionLineage
from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec

LLM_REFUSAL = "Budget exceeded: max LLM calls reached."
TOOL_REFUSAL = "Budget exceeded: max tool calls reached."


class _Llm:
    """Answers ``ok``; with ``tools_per_reply`` it asks for that many tool calls on every reply."""

    kind = "openai"

    def __init__(self, tools_per_reply: int = 0) -> None:
        self.calls = 0
        self._tools = tools_per_reply

    async def achat_completion(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        self.calls += 1
        if not self._tools:
            return {"role": "assistant", "content": "ok", "finish_reason": "stop"}
        calls = [
            {"id": f"c{i}", "type": "function", "function": {"name": "t", "arguments": "{}"}}
            for i in range(self._tools)
        ]
        return {"role": "assistant", "content": None, "tool_calls": calls, "finish_reason": "tool_calls"}


class _Tools:
    def __init__(self) -> None:
        self.runs = 0

    def has_tools(self) -> bool:
        return True

    def list_openai_tools(self, ctx: Any = None) -> list[dict[str, Any]]:  # noqa: ARG002
        spec = {"name": "t", "description": "d", "parameters": {"type": "object", "properties": {}}}
        return [{"type": "function", "function": spec}]

    def call_tool(self, name: str, arguments: dict[str, Any], **kwargs: Any) -> str:  # noqa: ARG002
        self.runs += 1
        return "result"


class _Run:
    def __init__(
        self,
        budget: dict[str, Any],
        *,
        llm: _Llm | None = None,
        tools: _Tools | None = None,
        plugin: object | None = None,
        governance: bool = True,
        **config: Any,
    ) -> None:
        self.llm = llm or _Llm()
        self.tools = tools
        self.spec = {"budget": budget}
        manifest = {"metadata": {"name": "a"}, "spec": self.spec}
        binding = parse_gov_spec(None)
        if config.get("hitl_on_tool"):
            binding = replace(binding, hitl_on_tool=True)
        cfg = build_kernel_config(binding, agent_spec=self.spec)
        if plugin is not None:
            cfg = replace(cfg, egress_governance_plugin=plugin)
        if not governance:
            cfg = replace(cfg, enable_governance=False)
        if config:
            cfg = replace(cfg, **config)
        self.config = cfg
        self.engine = LiveLlmEngine(
            manifest=manifest,
            llm_provider=self.llm,
            use_cache=False,
            model="stub",
            use_tool_loop=tools is not None,
            tool_provider=tools,
        )
        self.instance = RuntimeInstance.from_parts(config=cfg, engine=self.engine, enable_observability=False)

    def turn(self, text: str = "go") -> list[str]:
        trace = self.instance.run_user_text(text)
        return [str(getattr(item, "content", item)) for item in trace.client_responses]


@pytest.fixture(autouse=True)
def _quiet() -> Any:
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def test_llm_ceiling_refuses_every_later_turn_with_the_same_answer() -> None:
    run = _Run({"max_llm_calls": 2})
    answers = [run.turn(f"t{i}") for i in range(4)]
    assert answers == [["ok"], ["ok"], [LLM_REFUSAL], [LLM_REFUSAL]]
    assert run.llm.calls == 2


def test_tool_ceiling_stops_the_tool_and_answers_the_refusal() -> None:
    run = _Run({"max_tool_calls": 1}, llm=_Llm(tools_per_reply=1), tools=_Tools())
    answers = [run.turn(f"t{i}") for i in range(3)]
    assert answers == [[TOOL_REFUSAL]] * 3
    assert run.tools.runs == 1


def test_a_batch_of_tool_calls_runs_up_to_the_ceiling() -> None:
    run = _Run({"max_tool_calls": 2}, llm=_Llm(tools_per_reply=3), tools=_Tools())
    assert run.turn() == [TOOL_REFUSAL]
    assert run.tools.runs == 2


class _BlockFirstLlmCall:
    """Refuses the first LLM call, passes everything else."""

    def __init__(self) -> None:
        self.refused = False

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        if intent.op == "LLM_CALL" and not self.refused:
            self.refused = True
            return GovDecision.BLOCK, "block", "not now"
        return GovDecision.ALLOW, "block", "ok"


def test_a_call_another_plugin_refused_is_not_counted() -> None:
    run = _Run({"max_llm_calls": 1}, plugin=_BlockFirstLlmCall())
    assert run.turn("blocked") == []
    assert run.llm.calls == 0
    assert run.turn("allowed") == ["ok"]
    assert run.turn("over") == [LLM_REFUSAL]
    assert run.llm.calls == 1


class _ModifyEveryLlmCall:
    """Lets the call through with a (here empty) patch: a MODIFY call is made, so it counts."""

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        if intent.op == "LLM_CALL":
            return GovDecision.MODIFY, "modify", "patched"
        return GovDecision.ALLOW, "modify", "ok"


def test_a_modified_call_is_counted() -> None:
    run = _Run({"max_llm_calls": 1}, plugin=_ModifyEveryLlmCall())
    assert run.turn("first") == ["ok"]
    assert run.turn("second") == [LLM_REFUSAL]
    assert run.llm.calls == 1


class _HoldEveryLlmCall:
    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[GovDecision, str, str]:  # noqa: ARG002
        if intent.op == "LLM_CALL":
            return GovDecision.HITL, "hold", "ask a human"
        return GovDecision.ALLOW, "hold", "ok"


def test_a_call_judged_again_after_a_human_approval_counts_once() -> None:
    run = _Run({"max_llm_calls": 2}, plugin=_HoldEveryLlmCall())
    for expected_calls in (1, 2):
        run.turn("go")
        assert run.llm.calls == expected_calls - 1
        held = min(run.instance.kernel.q.hitl_holds)
        run.instance.feed(HitlResolve(request_id=held, resolution=HitlResolveChoice.ALLOW))
        assert run.llm.calls == expected_calls
    run.turn("over")
    held = min(run.instance.kernel.q.hitl_holds)
    trace = run.instance.feed(HitlResolve(request_id=held, resolution=HitlResolveChoice.ALLOW))
    assert [str(getattr(item, "content", item)) for item in trace.client_responses] == [LLM_REFUSAL]
    assert run.llm.calls == 2


def test_the_summarizer_call_counts_against_the_llm_ceiling() -> None:
    run = _Run({"max_llm_calls": 2})
    assert run.turn() == ["ok"]
    assert asyncio.run(engine_summary_call(run.engine)([{"role": "user", "content": "x"}])) == "ok"
    with pytest.raises(RuntimeError) as refused:
        asyncio.run(engine_summary_call(run.engine)([{"role": "user", "content": "y"}]))
    assert str(refused.value) == "history summarizer: LLM call budget exceeded (spec.budget.max_llm_calls)"
    assert run.llm.calls == 2


def test_with_governance_off_the_ceiling_still_applies() -> None:
    run = _Run({"max_llm_calls": 2}, governance=False)
    answers = [run.turn(f"t{i}") for i in range(4)]
    assert answers == [["ok"], ["ok"], [LLM_REFUSAL], [LLM_REFUSAL]]
    assert run.llm.calls == 2


def test_a_ceiling_keeps_the_default_governance_policy() -> None:
    """``hitl_on_tool`` holds a tool call whether or not ``spec.budget`` is set."""
    holds = []
    for budget in ({}, {"max_llm_calls": 9}):
        run = _Run(budget, llm=_Llm(tools_per_reply=1), tools=_Tools(), hitl_on_tool=True)
        run.turn()
        holds.append((bool(run.instance.kernel.q.hitl_holds), run.tools.runs))
    assert holds == [(True, 0), (True, 0)]


@pytest.mark.parametrize(
    ("ceiling", "calls_allowed"),
    [(True, 1), (3.0, 3), (2.5, 3), (-1, 0), (0, 0)],
)
def test_odd_ceilings_keep_the_result_they_always_had(ceiling: Any, calls_allowed: int) -> None:
    run = _Run({"max_llm_calls": ceiling})
    answers = [run.turn(f"t{i}") for i in range(5)]
    assert run.llm.calls == calls_allowed
    assert answers[:calls_allowed] == [["ok"]] * calls_allowed
    assert answers[calls_allowed:] == [[LLM_REFUSAL]] * (5 - calls_allowed)


class _Store:
    USES = frozenset({"state.save", "state.restore"})

    def __init__(self) -> None:
        self.payload: dict[str, Any] | None = None

    def save(self, snap: Any, *, label: str = "") -> Path:  # noqa: ARG002
        self.payload = json.loads(json.dumps(snap))
        return Path("checkpoint.json")

    def load_payload(self, path: Path) -> dict[str, Any] | None:  # noqa: ARG002
        return self.payload


def test_calls_made_on_a_branch_that_was_backtracked_still_count() -> None:
    run = _Run({"max_llm_calls": 3})
    controller = type("C", (), {"_turn": 0, "agent_id": "a", "restore_turn": lambda self, turn: None})()
    session = Session(
        session_id="s",
        instance=run.instance,
        controller=controller,
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="s"),
        manifest_ref=ManifestRef.from_content({"name": "a", "spec": {}}),
    )
    store = _Store()
    assert run.turn("one") == ["ok"]
    session.checkpoint(store)
    assert run.turn("two") == ["ok"]
    session.backtrack(store, steps=1)
    assert run.turn("two again") == ["ok"]
    assert run.turn("three") == [LLM_REFUSAL]
    assert run.llm.calls == 3
