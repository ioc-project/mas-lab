#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bootstrap attaches manifest tool providers to engines."""

import asyncio
from pathlib import Path

import yaml
from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime


def test_instantiate_runtime_attaches_tool_provider(monkeypatch, tmp_path: Path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    monkeypatch.setattr(WorkspaceConfig, "load", lambda *a, **k: WorkspaceConfig({}))
    monkeypatch.setattr(UserConfig, "load", lambda *a, **k: UserConfig({}))
    monkeypatch.setenv("OPENAI_API_KEY", "ci-test-unused")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)
    tool_dir = tmp_path / "tools"
    tool_dir.mkdir()
    (tool_dir / "calc.py").write_text(
        """
class CalcTool:
    def on_collect_tools(self, **_):
        return [{"name": "calculator", "description": "calc", "parameters": {"type": "object", "properties": {}}}]
    def on_execute_tool(self, name, args, **_):
        return {"ok": True}
""",
        encoding="utf-8",
    )
    (tool_dir / "calculator.tool.yaml").write_text(
        yaml.safe_dump(
            {
                "kind": "Tool",
                "metadata": {"name": "calculator"},
                "spec": {"impl": {"module_path": "./calc.py", "class_name": "CalcTool"}},
            }
        ),
        encoding="utf-8",
    )
    manifest = {
        "metadata": {"name": "agent"},
        "spec": {
            "models": [{"id": "main", "model": "gpt-4o"}],
            "tools": [{"ref": "./tools/calculator.tool.yaml"}],
        },
    }
    instance, _ = instantiate_runtime(
        InstantiationOptions(
            agent_manifest=manifest,
            manifest_dir=tmp_path,
            resolved_infra=infra,
            enable_observability=False,
            enable_governance=False,
        )
    )
    from mas.runtime.engine.leaf import leaf_engine

    leaf = leaf_engine(instance.driver.engine)
    assert getattr(leaf, "tool_provider", None) is not None
    assert leaf.tool_provider.has_tools()


def test_goodmem_seed_and_search_use_the_configured_space(monkeypatch, tmp_path):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.library.standard.plugins.memory.goodmem import GoodMemMemoryProvider
    from mas.runtime.engine.leaf import leaf_engine

    space_id = "1e928abd-25f6-4518-aa79-224532743707"
    stored = {}

    def write_many(provider, payloads):
        stored[str(provider.space_id)] = list(payloads)

    def read_memory(provider, memory_type, query):
        assert (memory_type, query) == ("semantic", {"search": "budget"})
        return {"items": stored[str(provider.space_id)]}

    monkeypatch.setattr(GoodMemMemoryProvider, "write_many", write_many)
    monkeypatch.setattr(GoodMemMemoryProvider, "read_memory", read_memory)
    fact = {"key": "f004", "content": "Daily budget is $200", "source": "profile"}
    unsourced = {"key": "f005", "content": "The hotel budget is $150"}
    empty_source = {"key": "f006", "content": "The meal budget is $50"}
    spec = {
        "models": [{"id": "main", "model": "gpt-4o"}],
        "tools": [{"ref": "samples:tools/memory-search.tool.yaml"}],
        "memory_seed": [fact, unsourced, {**empty_source, "source": ""}],
        "memory": {
            "seed_in_context": False,
            "types": [
                {
                    "name": "semantic",
                    "backend": "goodmem",
                    "params": {
                        "url": "https://goodmem.example",
                        "space_id": space_id,
                        "api_key": {"secret": "goodmem"},
                    },
                }
            ],
        },
    }
    runtime, _ = instantiate_runtime(
        InstantiationOptions(
            agent_manifest={"metadata": {"name": "moderator"}, "spec": spec},
            manifest_dir=tmp_path,
            resolved_infra=resolve_infra_refs(["standard:openai"], anchor=tmp_path),
            enable_observability=False,
            enable_governance=False,
        )
    )
    ctx = runtime.driver.ctx
    assert not ctx.memory_seeds
    provider = leaf_engine(runtime.driver.engine).tool_provider
    result = asyncio.run(provider.acall_tool("memory-search", {"query": "budget"}, ctx=ctx))
    assert result["items"] == [fact, unsourced, empty_source]
