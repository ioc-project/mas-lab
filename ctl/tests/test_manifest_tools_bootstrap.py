#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bootstrap attaches manifest tool providers to engines."""

import asyncio
from pathlib import Path

import pytest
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


def _start_memory_agent(tmp_path, layer, seeds=()):
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.runtime.engine.leaf import leaf_engine

    spec = {
        "models": [{"id": "main", "model": "gpt-4o"}],
        "tools": [{"ref": "samples:tools/memory-search.tool.yaml"}],
        "memory_seed": list(seeds),
        "memory": {"seed_in_context": False, "types": [layer]},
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
    return runtime.driver.ctx, leaf_engine(runtime.driver.engine).tool_provider


@pytest.fixture
def registered_store():
    from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
    from mas.runtime.registry import register_plugin, unregister_plugin

    # Exercise installed-provider lookup using the real SQLite implementation.
    urn = "mas.mem.test_store"
    register_plugin(urn, SemanticMemoryPlugin, shortcuts=["test-store"], attributes={"plugin_type": "memory"})
    yield SemanticMemoryPlugin
    unregister_plugin(urn)


def test_seed_and_search_use_the_configured_memory_plugin(registered_store, tmp_path):
    db_path = tmp_path / "selected.sqlite"
    layer = {"name": "semantic", "backend": "test-store", "params": {"db_path": str(db_path)}}
    seeds = [
        {"key": "f004", "content": "Daily budget is $200", "source": "profile"},
        {"key": "f005", "content": "The hotel budget is $150"},
        {"key": "f006", "content": "The meal budget is $50", "source": ""},
    ]
    ctx, tools = _start_memory_agent(tmp_path, layer, seeds)
    assert not ctx.memory_seeds
    result = asyncio.run(tools.acall_tool("memory-search", {"query": "budget"}, ctx=ctx))
    assert db_path.is_file()
    assert {item["key"]: item["metadata"]["source"] for item in result["items"]} == {
        "f004": "profile",
        "f005": "manual",
        "f006": "manual",
    }


@pytest.mark.parametrize(
    ("name", "custom_path"),
    [("semantic", True), ("mas.mem.semantic", True), ("SEMANTIC", False), ("MAS.MEM.SEMANTIC", True)],
)
def test_sqlite_backend_uses_the_agent_database(tmp_path, monkeypatch, name, custom_path):
    from mas.library.standard.plugins.memory.semantic_store import default_store_path

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    layer = {"name": "semantic", "backend": name}
    expected = default_store_path("moderator")
    if custom_path:
        layer["params"] = {"db_path": str(tmp_path / "{agent_id}-custom.sqlite")}
        expected = tmp_path / "moderator-custom.sqlite"

    ctx, tools = _start_memory_agent(tmp_path, layer, [{"key": "f004", "content": "Daily budget is $200"}])
    result = asyncio.run(tools.acall_tool("memory-search", {"query": "budget"}, ctx=ctx))
    assert [item["key"] for item in result["items"]] == ["f004"]
    assert expected.is_file()
    if custom_path:
        assert not default_store_path("moderator").exists()


@pytest.mark.parametrize(("method", "subject"), [("write_memory", "f004"), ("write_many", "memory seeds")])
def test_bootstrap_reports_rejected_seeds(registered_store, tmp_path, monkeypatch, method, subject):
    layer = {"name": "semantic", "backend": "test-store"}
    error = {"status": "error", "error": "quota exceeded"}
    monkeypatch.setattr(registered_store, method, lambda *args: error, raising=False)
    with pytest.raises(RuntimeError, match=f"{subject}.*quota exceeded"):
        _start_memory_agent(tmp_path, layer, [{"key": "f004", "content": "Daily budget is $200"}])


def test_search_preserves_provider_errors(registered_store, tmp_path, monkeypatch):
    layer = {"name": "semantic", "backend": "test-store"}
    error = {"status": "error", "error": "backend unavailable"}
    monkeypatch.setattr(registered_store, "read_memory", lambda *args: error)
    ctx, tools = _start_memory_agent(tmp_path, layer)
    assert asyncio.run(tools.acall_tool("memory-search", {"query": "budget"}, ctx=ctx)) == error


def test_unknown_semantic_backend_reports_the_missing_plugin():
    from mas.runtime.registry.semantic_memory import open_semantic_backend

    layer = {"name": "semantic", "backend": "uninstalled-test-plugin"}
    with pytest.raises(ValueError, match="uninstalled-test-plugin.*not registered"):
        open_semantic_backend({"types": [layer]})
    assert open_semantic_backend({"enabled": False, "types": [layer]}) is None
    assert open_semantic_backend("semantic") is None


@pytest.mark.parametrize(
    ("layers", "field"),
    [
        (None, "spec.memory.types"),
        ("semantic", "spec.memory.types"),
        ([{"name": "working"}, None], "spec.memory.types[1]"),
        ([{"name": "semantic", "backend": 42}], "spec.memory.types[0].backend"),
        ([{"name": "semantic", "backend": "semantic", "params": None}], "spec.memory.types[0].params"),
        ([{"name": "semantic", "params": ["invalid"]}], "spec.memory.types[0].params"),
        ([{"name": "semantic", "params": {1: "invalid"}}], "spec.memory.types[0].params"),
    ],
)
def test_invalid_semantic_backend_reports_the_manifest_field(layers, field):
    from mas.runtime.registry.semantic_memory import open_semantic_backend

    with pytest.raises(ValueError) as exc:
        open_semantic_backend({"types": layers})
    assert str(exc.value).startswith(f"{field} must be ")
