#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compile overlays + runtime defaults into a resolved Agent/MAS spec."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.compile import (
    CompileError,
    as_bundle_document,
    compile_manifest,
    compiled_documents,
    fill_agent_defaults,
    fill_mas_defaults,
    resolve_layout,
    write_compiled,
)
from mas.ctl.session.flavour_control import control_row_from_path

REPO_ROOT = Path(__file__).resolve().parents[2]
TUTORIAL_1 = REPO_ROOT / "docs/tutorials/01-building-an-agent"
TUTORIAL_2 = REPO_ROOT / "docs/tutorials/02-creating-a-mas"


def _tool_refs(agent: dict) -> list[str]:
    tools = (agent.get("spec") or {}).get("tools") or []
    refs: list[str] = []
    for item in tools:
        if isinstance(item, str):
            refs.append(item)
        elif isinstance(item, dict) and item.get("ref"):
            refs.append(str(item["ref"]))
    return refs


def test_fill_agent_defaults_fills_omitted_runtime_fields() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "bare"},
        "spec": {"description": "blank slate"},
    }
    filled = fill_agent_defaults(doc)
    spec = filled["spec"]
    assert spec["design_pattern"]["type"]
    assert "max_steps" not in spec["design_pattern"]["params"]
    assert spec["design_pattern"]["params"]["max_cot_pass"] == 1
    assert spec["design_pattern"]["params"]["parallel"] is True
    assert spec["models"][0]["model"] == "any"
    assert "context_window" not in spec["models"][0]
    cm = spec["context_manager"]
    assert cm["type"] == "summarising"
    assert cm["params"]["keep_turns"] == 10
    assert cm["params"]["hysteresis_ratio"] == 0.1
    assert "max_tokens" not in cm["params"]["trimmer"]
    assert cm["params"]["trimmer"]["reserve_tokens"] == 2000
    assert cm["params"]["trimmer"]["safety_margin_ratio"] == 0.1
    assert cm["params"]["trimmer"]["on_trim"] == "warn"  # a default shown in the compiled file
    assert spec["assembler"]["type"] == "assembler"
    assert spec["assembler"]["params"]["emit_segments"] is True
    assert spec["assembler"]["params"]["always_reassemble"] is False
    assert spec["communication"]["receive_api"]["type"] == "on-delegation"
    assert spec["communication"]["receive_api"]["params"]["when_busy"] == "queue"
    assert "design_pattern" not in doc["spec"]
    assert "receive_api" not in doc["spec"].get("communication", {})


def test_fill_agent_defaults_fills_when_busy_from_the_named_plugin() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "desk"},
        "spec": {"description": "x", "communication": {"receive_api": "inbox"}},
    }
    filled = fill_agent_defaults(doc)
    assert filled["spec"]["communication"]["receive_api"]["type"] == "inbox"
    assert filled["spec"]["communication"]["receive_api"]["params"]["when_busy"] == "queue"
    kept = fill_agent_defaults(
        {
            "apiVersion": "mas/v1",
            "kind": "Agent",
            "metadata": {"name": "desk"},
            "spec": {
                "description": "x",
                "communication": {"receive_api": {"type": "on-delegation", "params": {"when_busy": "busy"}}},
            },
        }
    )
    assert kept["spec"]["communication"]["receive_api"]["params"]["when_busy"] == "busy"


def test_fill_mas_defaults_writes_any() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "MAS",
        "metadata": {"name": "team"},
        "spec": {"agency": {"agents": []}},
    }
    filled = fill_mas_defaults(doc)
    assert filled["spec"]["models"][0] == {"id": "main", "model": "any"}
    pinned = fill_mas_defaults(
        {
            "apiVersion": "mas/v1",
            "kind": "MAS",
            "metadata": {"name": "team"},
            "spec": {"models": [{"id": "main", "model": "gpt-4o"}]},
        }
    )
    assert pinned["spec"]["models"][0]["model"] == "gpt-4o"


def test_fill_agent_defaults_preserves_explicit_model() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "qa"},
        "spec": {
            "description": "qa",
            "models": [{"model": "gpt-4o", "max_tokens": 1500, "context_window": 64000}],
            "design_pattern": {"type": "cot"},
        },
    }
    filled = fill_agent_defaults(doc)
    assert filled["spec"]["models"][0]["model"] == "gpt-4o"
    assert filled["spec"]["design_pattern"]["type"] == "cot"
    trimmer = filled["spec"]["context_manager"]["params"]["trimmer"]
    assert trimmer["max_tokens"] == 64000
    assert trimmer["reserve_tokens"] == 1500
    assert "summary_threshold" not in filled["spec"]["context_manager"]["params"]
    assert trimmer["safety_margin_ratio"] == 0.1
    assert filled["spec"]["assembler"]["type"] == "assembler"
    assert filled["spec"]["context_manager"]["params"]["summarizer"] == "llm"


def test_fill_agent_defaults_accepts_design_pattern_string_shorthand() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "qa"},
        "spec": {"description": "qa", "design_pattern": "cot"},
    }
    filled = fill_agent_defaults(doc)
    assert filled["spec"]["design_pattern"]["type"] == "cot"
    assert "max_steps" not in filled["spec"]["design_pattern"]["params"]


def test_fill_agent_defaults_preserves_explicit_assembler() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "qa"},
        "spec": {
            "description": "qa",
            "assembler": {"type": "assembler", "params": {"emit_segments": False}},
        },
    }
    filled = fill_agent_defaults(doc)
    assert filled["spec"]["assembler"]["type"] == "assembler"
    assert filled["spec"]["assembler"]["params"]["emit_segments"] is False


def test_fill_agent_defaults_rejects_removed_context_plugin() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "qa"},
        "spec": {"description": "qa", "context_plugin": "assembler"},
    }
    with pytest.raises(CompileError, match="spec.assembler"):
        fill_agent_defaults(doc)


def test_fill_agent_defaults_translates_working_memory_compaction() -> None:
    """Compile must alias compaction before filling CM defaults, or keep_recent
    would be overwritten by the package summarising default."""
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "capped"},
        "spec": {
            "description": "capped",
            "working_memory": {"compaction": {"strategy": "keep_recent", "max_messages": 4}},
        },
    }
    filled = fill_agent_defaults(doc)
    cm = filled["spec"]["context_manager"]
    assert cm["type"] == "stack"
    assert cm["params"]["max_messages"] == 4
    assert "max_tokens" not in cm["params"]["trimmer"]


def test_fill_agent_defaults_compaction_summarize_model() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "cheap-sum"},
        "spec": {
            "description": "cheap-sum",
            "working_memory": {
                "compaction": {
                    "strategy": "summarize",
                    "model": "gpt-4o-mini",
                    "keep_turns": 4,
                }
            },
        },
    }
    filled = fill_agent_defaults(doc)
    params = filled["spec"]["context_manager"]["params"]
    assert filled["spec"]["context_manager"]["type"] == "summarising"
    assert params["keep_turns"] == 4
    assert params["summarizer"] == {"type": "llm", "params": {"model": "gpt-4o-mini"}}
    assert "summary_threshold" not in params


def test_fill_agent_defaults_preserves_summarizer_model_id() -> None:
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "sum-id"},
        "spec": {
            "description": "sum-id",
            "models": [
                {"id": "main", "model": "gpt-4o", "max_tokens": 2000},
                {"id": "summarizer", "model": "gpt-4o-mini"},
            ],
            "context_manager": {
                "type": "summarising",
                "params": {
                    "summarizer": {"type": "llm", "params": {"model": "summarizer"}},
                },
            },
        },
    }
    filled = fill_agent_defaults(doc)
    params = filled["spec"]["context_manager"]["params"]
    assert params["summarizer"]["params"]["model"] == "summarizer"
    assert "summary_threshold" not in params


def test_compile_mas_entry_control_without_workflow_matches_nobody(tmp_path: Path) -> None:
    (tmp_path / "desk.yaml").write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: desk}\nspec: {}\n", encoding="utf-8"
    )
    (tmp_path / "bill.yaml").write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: bill}\nspec: {}\n", encoding="utf-8"
    )
    mas = tmp_path / "mas.yaml"
    mas.write_text(
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: pair}\n"
        "spec:\n  agency:\n    agents:\n      - {id: desk, ref: desk.yaml}\n      - {id: bill, ref: bill.yaml}\n",
        encoding="utf-8",
    )
    control = tmp_path / "entry.yaml"
    control.write_text(
        "apiVersion: control/v1\nkind: Control\nmetadata: {name: entry}\n"
        "spec:\n  agents: $entry\n  governance: [sample_governance]\n",
        encoding="utf-8",
    )
    compiled = compile_manifest(mas, validate=False, control_rows=[control_row_from_path(control)])
    for agent_id in ("desk", "bill"):
        assert "sample_governance" not in ((compiled.agents[agent_id].get("spec") or {}).get("governance") or []), (
            agent_id
        )


def test_compile_mas_entry_control_uses_workflow_entry(tmp_path: Path) -> None:
    (tmp_path / "desk.yaml").write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: desk}\nspec: {}\n", encoding="utf-8"
    )
    (tmp_path / "bill.yaml").write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: bill}\nspec: {}\n", encoding="utf-8"
    )
    mas = tmp_path / "mas.yaml"
    mas.write_text(
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: pair}\n"
        "spec:\n  agency:\n    agents:\n      - {id: desk, ref: desk.yaml}\n      - {id: bill, ref: bill.yaml}\n"
        "  workflow:\n    entry: bill\n",
        encoding="utf-8",
    )
    control = tmp_path / "entry.yaml"
    control.write_text(
        "apiVersion: control/v1\nkind: Control\nmetadata: {name: entry}\n"
        "spec:\n  agents: $entry\n  governance: [sample_governance]\n",
        encoding="utf-8",
    )
    compiled = compile_manifest(mas, validate=False, control_rows=[control_row_from_path(control)])
    from mas.ctl.session.flavour_control import control_lists_for_agent

    row = control_row_from_path(control)
    assert control_lists_for_agent([row], agent_id="desk", entry_id="bill").get("governance", []) == []
    assert control_lists_for_agent([row], agent_id="bill", entry_id="bill")["governance"] == ["sample_governance"]
    assert "governance" not in (compiled.agents["desk"].get("spec") or {})
    assert "governance" not in (compiled.agents["bill"].get("spec") or {})


def test_compile_minus_o_control_does_not_copy_governance() -> None:
    compiled = compile_manifest(
        TUTORIAL_1 / "agent.yaml",
        [TUTORIAL_1 / "controls/governance-hitl.yaml"],
        validate=False,
    )
    assert compiled.agent is not None
    assert "governance" not in compiled.agent["spec"]
    assert "observability" not in compiled.agent["spec"]
    from mas.ctl.session.flavour_control import control_lists_for_agent, control_row_from_path

    row = control_row_from_path(TUTORIAL_1 / "controls/governance-hitl.yaml")
    gov = control_lists_for_agent([row], agent_id="desk", entry_id="desk")["governance"]
    assert gov[0]["sample_governance"]["hitl_on_tool"] is True


def test_compile_with_hardened_does_not_copy_control_lists() -> None:
    control = REPO_ROOT / "library-standard/src/mas/library/standard/controls/with-hardened.yaml"
    compiled = compile_manifest(
        TUTORIAL_1 / "agent.yaml", [], validate=False, control_rows=[control_row_from_path(control)]
    )
    assert compiled.agent is not None
    spec = compiled.agent["spec"]
    assert "budget" not in spec
    assert "governance" not in spec
    from mas.ctl.session.flavour_control import control_lists_for_agent

    lists = control_lists_for_agent([control_row_from_path(control)], agent_id="desk", entry_id="desk")
    names = [item if isinstance(item, str) else next(iter(item)) for item in lists["governance"]]
    assert names == ["budget", "gov_no_undeclared_peer", "gov_no_undeclared_tool", "retry_on_error"]


def test_compile_tutorial_1_stacks_overlays() -> None:
    compiled = compile_manifest(
        TUTORIAL_1 / "agent.yaml",
        [
            TUTORIAL_1 / "overlays/tools.yaml",
            TUTORIAL_1 / "overlays/skills.yaml",
            TUTORIAL_1 / "overlays/memory.yaml",
        ],
        validate=False,
    )
    assert compiled.kind == "Agent"
    assert compiled.agent is not None
    spec = compiled.agent["spec"]
    assert spec["skills"] == ["answer-formatting"]
    assert spec["memory"] == "semantic"
    refs = _tool_refs(compiled.agent)
    assert "samples:tools/web-search.tool.yaml" in refs
    assert "samples:tools/calc.tool.yaml" in refs
    assert "samples:tools/memory-search.tool.yaml" in refs
    context = spec["context"]
    assert "tool_usage" not in context  # tool descriptions reach the model on their own
    assert "memory_usage" in context
    assert spec["models"][0]["model"] == "gpt-4o"
    assert spec["design_pattern"]["type"]
    assert spec["context_manager"]["type"] == "summarising"
    assert spec["context_manager"]["params"]["keep_turns"] == 10
    assert spec["context_manager"]["params"]["hysteresis_ratio"] == 0.1
    assert spec["context_manager"]["params"]["trimmer"]["max_tokens"] == spec["models"][0]["context_window"]
    assert spec["context_manager"]["params"]["trimmer"]["safety_margin_ratio"] == 0.1
    assert spec["assembler"]["type"] == "assembler"
    assert spec["communication"]["receive_api"]["type"] == "on-delegation"
    assert spec["communication"]["receive_api"]["params"]["when_busy"] == "queue"


def test_compile_rejects_mas_overlay_on_agent() -> None:
    with pytest.raises(CompileError, match="MAS overlay"):
        compile_manifest(
            TUTORIAL_1 / "agent.yaml",
            [TUTORIAL_2 / "overlays/linear.yaml"],
            validate=False,
        )


def test_compile_tutorial_2_linear_overlay_rewrites_topology() -> None:
    compiled = compile_manifest(
        TUTORIAL_2 / "mas.yaml",
        [TUTORIAL_2 / "overlays/linear.yaml"],
        validate=False,
    )
    assert compiled.kind == "MAS"
    assert compiled.agent_ids == ["moderator", "schedule_agent", "itinerary_agent", "concierge_agent"]
    workflow = (compiled.mas or {}).get("spec", {}).get("workflow") or {}
    assert workflow.get("entry") == "moderator"
    assert "moderator" in compiled.agents
    assert compiled.agents["moderator"]["spec"]["design_pattern"]["type"] == "deterministic_linear"
    assert compiled.agents["moderator"]["spec"]["communication"]["receive_api"]["type"] == "on-delegation"
    assert compiled.agents["moderator"]["spec"]["communication"]["receive_api"]["params"]["when_busy"] == "queue"
    bundle = as_bundle_document(compiled)
    inlined = bundle["spec"]["agency"]["agents"]
    assert [a["metadata"]["name"] for a in inlined] == compiled.agent_ids
    assert all(a.get("kind") == "Agent" for a in inlined)
    tree_docs = compiled_documents(compiled, "tree")
    assert set(tree_docs) >= {"mas.yaml", "agents/moderator/agent.yaml"}
    tree_agents = tree_docs["mas.yaml"]["spec"]["agency"]["agents"]
    assert all(set(row) <= {"id", "ref"} for row in tree_agents)
    assert tree_agents[0]["ref"] == "agents/moderator/agent.yaml"


def test_resolve_layout_auto_uses_path_shape(tmp_path: Path) -> None:
    assert resolve_layout(None, "auto") == "bundle"
    assert resolve_layout(tmp_path / "out.yaml", "auto") == "bundle"
    assert resolve_layout(tmp_path / "compiled", "auto") == "tree"
    with pytest.raises(CompileError, match="directory"):
        resolve_layout(tmp_path / "out.yaml", "tree")
    with pytest.raises(CompileError, match="requires --output"):
        resolve_layout(None, "tree")


def test_write_compiled_agent_file_and_mas_tree(tmp_path: Path) -> None:
    agent = compile_manifest(
        TUTORIAL_1 / "agent.yaml",
        [TUTORIAL_1 / "overlays/tools.yaml"],
        validate=False,
    )
    agent_out = tmp_path / "qa.yaml"
    written = write_compiled(agent, output=agent_out, layout="bundle", header=False)
    assert written == [agent_out]
    loaded = yaml.safe_load(agent_out.read_text(encoding="utf-8"))
    assert loaded["kind"] == "Agent"
    assert "samples:tools/web-search.tool.yaml" in _tool_refs(loaded)

    mas = compile_manifest(
        TUTORIAL_2 / "mas.yaml",
        [TUTORIAL_2 / "overlays/linear.yaml"],
        validate=False,
    )
    mas_dir = tmp_path / "team"
    written = write_compiled(mas, output=mas_dir, layout="tree", header=False)
    names = {path.name for path in written}
    assert "mas.yaml" in names
    assert (mas_dir / "agents/schedule-agent/agent.yaml").is_file()
    mas_doc = yaml.safe_load((mas_dir / "mas.yaml").read_text(encoding="utf-8"))
    assert mas_doc["spec"]["agency"]["agents"][0]["ref"] == "agents/moderator/agent.yaml"


def _agent(*rows: dict) -> dict:
    return {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "a"}, "spec": {"models": list(rows)}}


def _compiled_row(row: dict, *, infra=None) -> dict:
    return fill_agent_defaults(_agent(row), resolved_infra=infra)["spec"]["models"][0]


def test_compile_writes_the_limits_a_run_resolves_for_a_concrete_model():
    row = _compiled_row({"id": "main", "model": "gpt-4o"})
    assert row["context_window"] == 128000 and row["on_truncation"] == "warn"
    assert "max_tokens" not in row  # nothing sets a cap: none is written and none is sent


def test_compile_takes_what_the_infra_generation_block_sets_for_what_the_row_leaves_out():
    from mas.ctl.compose.models import ResolvedInfra

    infra = ResolvedInfra(llm_proxy={"generation": {"on_truncation": "escalate", "max_tokens": 900}})
    row = _compiled_row({"id": "main", "model": "gpt-4o"}, infra=infra)
    assert row["on_truncation"] == "escalate" and row["max_tokens"] == 900
    # the row's own value wins over the infra, and is kept as written
    row = _compiled_row({"id": "main", "model": "gpt-4o", "on_truncation": "error", "max_tokens": 50}, infra=infra)
    assert row["on_truncation"] == "error" and row["max_tokens"] == 50


def test_compile_leaves_an_any_row_and_an_unlisted_window_alone():
    assert "context_window" not in _compiled_row({"id": "main", "model": "any"})
    row = _compiled_row({"id": "main", "model": "custom-unlisted-model"})
    assert "context_window" not in row  # the 128,000 guess is never written as if it were known


def test_the_reserve_for_the_answer_follows_the_cap_else_the_model_maximum():
    def reserve(row: dict) -> int:
        spec = fill_agent_defaults(_agent(row))["spec"]
        return spec["context_manager"]["params"]["trimmer"]["reserve_tokens"]

    assert reserve({"id": "main", "model": "gpt-4o", "max_tokens": 700}) == 700
    assert reserve({"id": "main", "model": "gpt-4o"}) == 16384  # no cap: the model may answer up to its maximum
    assert reserve({"id": "main", "model": "custom-unlisted-model"}) == 2000


def test_compile_does_not_fail_when_a_model_cannot_be_resolved(monkeypatch):
    """Two proxies claiming one model is reported by the run, not raised by compile: the row is left as written."""
    from mas.ctl.session import engine_factory

    def _ambiguous(*_args, **_kwargs):
        raise ValueError("model 'gpt-4o' is claimed by more than one LLMProxy")

    monkeypatch.setattr(engine_factory, "resolve_model_name", _ambiguous)
    row = _compiled_row({"id": "main", "model": "gpt-4o"})
    assert row == {"id": "main", "model": "gpt-4o"}
