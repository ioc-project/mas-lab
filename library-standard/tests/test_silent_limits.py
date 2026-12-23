#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A limit that changes what a run does is never silent: it leaves one ``limit_applied`` event."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from mas.library.standard.plugins.context.assembler import ContextAssemblerPlugin, MaxTokenStrategy
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.library.standard.plugins.engine_tools.subagent_spawner import SubagentSpawner
from mas.runtime.contracts.context_assembly import assemble_llm_messages
from mas.runtime.contracts.context_contract import ContextPart, ContextPlacement
from mas.runtime.contracts.engine_tools import EngineToolBudgetExceeded


def _part(section: str, tokens: int, *, pinned: bool = False, priority: int = 50) -> ContextPart:
    return ContextPart(
        content="x",
        placement=next(iter(ContextPlacement)),
        priority=priority,
        source="test",
        section_id=section,
        token_estimate=tokens,
        pinned=pinned,
    )


def test_the_part_budget_strategy_leaves_one_event_per_eviction_pass() -> None:
    strategy = MaxTokenStrategy()
    parts = [_part("keep", 60, pinned=True), _part("a", 50, priority=10), _part("b", 50, priority=90)]
    kept = strategy.filter(parts, 120)
    assert [p.section_id for p in kept] == ["keep", "b"]
    (event,) = strategy.pop_limit_events()
    assert event["limit"] == "context_part_budget" and event["action"] == "evict"
    assert event["limit_value"] == 120 and event["evicted_parts"] == 1 and event["sections"] == ["a"]
    assert strategy.pop_limit_events() == []
    strategy.filter(parts[:2], 1000)  # everything fits: no decision, no event
    assert strategy.pop_limit_events() == []


def test_the_assembler_sends_the_evictions_through_the_limit_path() -> None:
    sent: list[dict[str, Any]] = []
    plugin = ContextAssemblerPlugin.__new__(ContextAssemblerPlugin)
    plugin.agent = SimpleNamespace(recorder=SimpleNamespace(emit=sent.append))
    plugin.agent_id = "a1"
    strategy = MaxTokenStrategy()
    strategy.filter([_part("a", 80), _part("b", 80)], 100)
    plugin._emit_limit_events(None, strategy)
    (evt,) = sent
    assert evt["kind"] == "limit_applied" and evt["agent_id"] == "a1" and evt["limit"] == "context_part_budget"


def test_a_history_trim_that_drops_messages_is_a_limit_event() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}-" + "x" * 300} for i in range(60)]
    ctx = AutoCtxAssembler(last_user_text="now", committed_messages=history)
    ctx.observability = SimpleNamespace(record_session=lambda kind, **f: seen.append((kind, f)))
    manifest = {"spec": {"context_manager": {"type": "stack", "params": {"trimmer": {"max_tokens": 4000}}}}}

    async def run() -> None:
        await assemble_llm_messages(ctx, manifest=manifest, resolved_model="m")

    asyncio.run(run())
    trims = [f for kind, f in seen if kind == "limit_applied" and f.get("limit") == "context_window"]
    assert len(trims) == 1
    assert trims[0]["action"] == "trim_oldest" and trims[0]["limit_value"] == 4000
    assert trims[0]["dropped_messages"] == ctx.context_usage_trimmed["dropped_messages"] > 0


def test_a_refused_spawn_is_a_limit_event_and_still_a_refusal() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    class Context:
        depth = 2

        def observability_of(self, _agent: str) -> Any:
            return SimpleNamespace(record_session=lambda kind, **f: seen.append((kind, f)))

        def spawn_instance(self, *_a: Any, **_k: Any) -> str:
            raise EngineToolBudgetExceeded("depth or spawn-count budget exceeded")

    template = SimpleNamespace(manifest={}, path=SimpleNamespace(parent=None), description="d")
    spawner = SubagentSpawner(parent_agent_id="boss", session_id="s", templates={"worker": template}, context=Context())
    text = asyncio.run(spawner.aspawn("worker", "do it"))
    assert text == "[spawn_subagent] blocked: depth or spawn-count budget exceeded"
    assert seen == [
        (
            "limit_applied",
            {"limit": "spawn_budget", "action": "refuse", "template": "worker", "parent_id": "boss", "depth": 2},
        )
    ]


def test_the_pre_call_hook_emits_what_the_part_budget_evicted() -> None:
    sent: list[dict[str, Any]] = []
    plugin = ContextAssemblerPlugin(token_budget=100)
    plugin.agent = SimpleNamespace(recorder=SimpleNamespace(emit=sent.append))
    plugin.agent_id = "a1"
    plugin.registry = SimpleNamespace(
        collect_results=lambda _hook, **_kw: [[_part("a", 80), _part("b", 80)]], execute_hooks=lambda *_a, **_k: None
    )
    plugin._always_reassemble = True
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    asyncio.run(plugin.on_pre_llm_call({"messages": messages}))
    assert [e["limit"] for e in sent if e["kind"] == "limit_applied"] == ["context_part_budget"]


def test_a_refused_spawn_with_no_observability_is_logged(caplog: Any) -> None:
    class Context:
        depth = 0

        def observability_of(self, _agent: str) -> Any:
            return None

        def spawn_instance(self, *_a: Any, **_k: Any) -> str:
            raise EngineToolBudgetExceeded("depth or spawn-count budget exceeded")

    template = SimpleNamespace(manifest={}, path=SimpleNamespace(parent=None), description="d")
    spawner = SubagentSpawner(parent_agent_id="boss", session_id="s", templates={"w": template}, context=Context())
    with caplog.at_level("WARNING"):
        asyncio.run(spawner.aspawn("w", "do it"))
    assert "spawn refused" in caplog.text
