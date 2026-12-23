#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Compile overlays + runtime defaults into a resolved Agent/MAS spec."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from mas.ctl.compile import (
    CompileError,
    as_bundle_document,
    compile_manifest,
    compiled_documents,
    fill_agent_defaults,
    resolve_layout,
    write_compiled,
)
from mas.ctl.session.flavour_control import control_row_from_path
from mas.ctl.validate import validate_data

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


def test_compile_with_a_control_does_not_copy_governance() -> None:
    row = control_row_from_path(TUTORIAL_1 / "controls/governance-hitl.yaml")
    compiled = compile_manifest(TUTORIAL_1 / "agent.yaml", [], validate=False, control_rows=[row])
    assert compiled.agent is not None
    assert "governance" not in compiled.agent["spec"]
    assert "observability" not in compiled.agent["spec"]
    from mas.ctl.session.flavour_control import control_lists_for_agent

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
    # the last row is optional: present only when an installed library provides gov_skill_allowed_tools
    assert [n for n in names if n != "gov_skill_allowed_tools"] == [
        "budget",
        "gov_no_undeclared_peer",
        "gov_no_undeclared_tool",
        "retry_on_error",
    ]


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
    assert spec["memory"]["facts"]["tools"] == {"search": "memory_search", "store": "memory_store"}
    assert "memory" in spec["system_plugins"]
    refs = _tool_refs(compiled.agent)
    assert "samples:tools/web-search.tool.yaml" in refs
    assert "samples:tools/calc.tool.yaml" in refs
    assert len(refs) == 2  # the memory tools come from spec.memory, not a tool manifest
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
    # a MAS file gets no models of its own; an agent file holds its own peers, not the team
    assert "models" not in mas_doc["spec"]
    agent_doc = yaml.safe_load((mas_dir / "agents/schedule-agent/agent.yaml").read_text(encoding="utf-8"))
    assert "agency" not in agent_doc["spec"]
    assert validate_data(agent_doc, kind="agent").ok


def test_compile_override_on_a_mas_without_models_adds_the_row(tmp_path: Path) -> None:
    compiled = compile_manifest(
        TUTORIAL_2 / "mas.yaml", [], overrides=(".mas.spec.models[0].temperature=0.5",), validate=False
    )
    assert compiled.mas["spec"]["models"][0]["temperature"] == 0.5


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


# --- file refs, overlay refs, run-time settings and --no-defaults -------------------------------------------------


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


_TOOL = """apiVersion: mas/v1
kind: Tool
metadata: {name: %s}
spec:
  description: a tool
  parameters: []
  impl: {module_path: ./%s_tool.py, class_name: T}
"""


def _project(tmp_path: Path) -> Path:
    """A MAS of two agents in ``agents/``; ``a`` names a tool by a relative ref."""
    _write(tmp_path / "tools/calc.tool.yaml", _TOOL % ("calc", "calc"))
    _write(tmp_path / "tools/calc_tool.py", "class T: pass\n")
    _write(
        tmp_path / "agents/a.yaml",
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: a}\nspec:\n  description: a\n"
        "  tools:\n    - ref: ../tools/calc.tool.yaml\n",
    )
    _write(
        tmp_path / "agents/b.yaml", "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: b}\nspec:\n  description: b\n"
    )
    return _write(
        tmp_path / "mas.yaml",
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: m}\nspec:\n  agency:\n    agents:\n"
        "      - {id: a, ref: ./agents/a.yaml}\n      - {id: b, ref: ./agents/b.yaml}\n"
        "  workflow:\n    entry: a\n    nodes:\n      - {id: a, delegates_to: [b]}\n      - {id: b}\n",
    )


def _validates(folder_or_file: Path) -> None:
    from mas.ctl.validate import validate_tree

    results = list(validate_tree(folder_or_file, strict=False, resolve_refs=True))
    assert results and all(result.ok for result in results), [
        (r.source, [i.message for i in r.issues if i.level == "error"]) for r in results
    ]


def test_a_compiled_tree_resolves_its_relative_tool_refs_from_where_it_is_written(tmp_path: Path) -> None:
    # kills: a tree written elsewhere whose `../tools/x` ref points at a folder that is not there
    mas = _project(tmp_path / "src")
    out = tmp_path / "out/deep"
    compiled = compile_manifest(mas)
    write_compiled(compiled, output=out, layout="tree", header=False)
    ref = _tool_refs(yaml.safe_load((out / "agents/a.yaml").read_text()))[0]
    assert (out / "agents" / ref).resolve() == (tmp_path / "src/tools/calc.tool.yaml").resolve()
    _validates(out)


def test_a_compiled_bundle_and_an_agent_file_resolve_their_refs_from_where_they_are_written(tmp_path: Path) -> None:
    # kills: refs rewritten for the tree layout only
    mas = _project(tmp_path / "src")
    bundle = tmp_path / "elsewhere/team.yaml"
    write_compiled(compile_manifest(mas), output=bundle, layout="bundle", header=False)
    inlined = yaml.safe_load(bundle.read_text())["spec"]["agency"]["agents"][0]
    assert (bundle.parent / _tool_refs(inlined)[0]).resolve() == (tmp_path / "src/tools/calc.tool.yaml").resolve()
    agent_out = tmp_path / "agent-out/a.yaml"
    write_compiled(compile_manifest(tmp_path / "src/agents/a.yaml"), output=agent_out, layout="bundle", header=False)
    assert (agent_out.parent / _tool_refs(yaml.safe_load(agent_out.read_text()))[0]).exists()


def test_library_and_absolute_refs_are_not_rewritten(tmp_path: Path) -> None:
    # kills: a portable ref (a library scheme) turned into a machine path
    from mas.ctl.compile_refs import rebase_file_refs

    doc = {"spec": {"tools": [{"ref": "samples:tools/calc.tool.yaml"}, {"ref": "/abs/x.tool.yaml"}, {"ref": "./y"}]}}
    out = rebase_file_refs(doc, tmp_path / "a", tmp_path / "b")
    assert [t["ref"] for t in out["spec"]["tools"]] == ["samples:tools/calc.tool.yaml", "/abs/x.tool.yaml", "../a/y"]


def test_a_tool_ref_an_overlay_adds_is_read_from_the_overlay_folder(tmp_path: Path) -> None:
    # kills: an overlay ref taken from the agent's folder: the overlay sits three folders deeper than the agent
    mas = _project(tmp_path / "src")
    _write(tmp_path / "src/extra/extra.tool.yaml", _TOOL % ("extra", "extra"))
    _write(tmp_path / "src/extra/extra_tool.py", "class T: pass\n")
    overlay = _write(
        tmp_path / "src/overlays/deep/er/add.yaml",
        "apiVersion: mas/v1\nkind: Overlay\nmetadata: {name: add}\nspec:\n  target: {kind: Agent, name: b}\n"
        "  patch:\n    tools:\n      $op:\n        add:\n          - ref: ../../../extra/extra.tool.yaml\n",
    )
    compiled = compile_manifest(mas, [overlay])
    ref = _tool_refs(compiled.agents["b"])[0]
    assert (tmp_path / "src/agents" / ref).resolve() == (tmp_path / "src/extra/extra.tool.yaml").resolve()
    assert "_overlay_dir" not in yaml.safe_dump(compiled.agents["b"])
    out = tmp_path / "out"
    write_compiled(compiled, output=out, layout="tree", header=False)
    _validates(out)


def test_a_standalone_agent_takes_an_overlay_tool_ref_from_the_overlay_folder(tmp_path: Path) -> None:
    # kills: the standalone path leaving the overlay's tag in the agent or reading the ref from the agent's folder
    _project(tmp_path)
    _write(tmp_path / "ovtools/extra.tool.yaml", _TOOL % ("extra", "extra"))
    _write(tmp_path / "ovtools/extra_tool.py", "class T: pass\n")
    overlay = _write(
        tmp_path / "overlays/a/b/add.yaml",
        "apiVersion: mas/v1\nkind: Overlay\nmetadata: {name: add}\nspec:\n  target: {kind: Agent}\n"
        "  patch:\n    tools:\n      $op:\n        add:\n          - ref: ../../../ovtools/extra.tool.yaml\n",
    )
    agent = compile_manifest(tmp_path / "agents/b.yaml", [overlay]).agent
    assert (tmp_path / "agents" / _tool_refs(agent)[0]).resolve() == (tmp_path / "ovtools/extra.tool.yaml").resolve()


def test_no_defaults_writes_only_what_the_author_set(tmp_path: Path) -> None:
    # kills: `--no-defaults` still injecting the next hops, the agency and the tool names derived from the MAS
    mas = _project(tmp_path)
    plain = compile_manifest(mas, fill_defaults=False, wire=False)
    spec = plain.agents["a"]["spec"]
    assert "communication" not in spec and "agency" not in spec
    assert spec["tools"] == [{"ref": "../tools/calc.tool.yaml"}]
    wired = compile_manifest(mas, fill_defaults=False)
    assert wired.agents["a"]["spec"]["communication"]["peers"] == [{"id": "b"}]  # the default path is unchanged
    assert plain.settings == {}


def test_the_header_lists_each_run_time_setting_under_the_spec_that_owns_it(tmp_path: Path) -> None:
    # kills: kernel defaults applied by the run and shown nowhere; a Control's own value hidden by the default
    from mas.ctl.compile import render_header

    mas = _project(tmp_path)
    control = _write(
        tmp_path / "c.yaml",
        "apiVersion: control/v1\nkind: Control\nmetadata: {name: c}\nspec:\n  governance:\n"
        "    - sample_governance: {max_gov_retries: 5}\n",
    )
    row = control_row_from_path(control, agents="b")
    compiled = compile_manifest(mas, control_rows=[row])
    assert compiled.settings["a"]["Control (or spec.governance)"]["max_gov_retries"] == 2
    assert compiled.settings["b"]["Control (or spec.governance)"]["max_gov_retries"] == 5
    assert "RuntimeEngine infra (spec.engine)" in compiled.settings["a"]
    header = render_header(compiled)
    assert "max_gov_retries=5" in header and "max_gov_retries=2" in header
    # an unset limit is not listed
    assert "max_auto_steps" not in header


def test_an_agent_ref_that_leaves_the_output_folder_is_written_under_agents(tmp_path: Path) -> None:
    # kills: `ref: ../esc/agent.yaml` writing the compiled agent beside the output folder, outside it
    src = tmp_path / "src"
    _write(src / "tools/calc.tool.yaml", _TOOL % ("calc", "calc"))
    _write(src / "tools/calc_tool.py", "class T: pass\n")
    _write(
        tmp_path / "esc/agent.yaml",
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: a}\nspec:\n  description: a\n",
    )
    mas = _write(
        src / "mas.yaml",
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: m}\nspec:\n  agency:\n    agents:\n"
        "      - {id: a, ref: ../esc/agent.yaml}\n  workflow:\n    entry: a\n    nodes:\n      - {id: a}\n",
    )
    out = tmp_path / "out"
    write_compiled(compile_manifest(mas), output=out, layout="tree", header=False)
    assert (out / "agents/a.yaml").is_file()
    assert not (out.parent / "esc/agent.yaml").read_text().count("communication")  # the source file is untouched
    assert [p.name for p in (tmp_path / "esc").iterdir()] == ["agent.yaml"]
    _validates(out)


def test_only_file_path_keys_are_rebased(tmp_path: Path) -> None:
    # kills: every dict key named `ref` rewritten as a file path, including one that is not a file of the agent
    from mas.ctl.compile_refs import rebase_file_refs

    doc = {
        "spec": {
            "tools": [{"ref": "./t.tool.yaml"}],
            "skills": [{"ref": "./s"}],
            "governance": [{"gov": {"ref": "./not-a-file"}}],
            "system_plugins": [{"subagents": {"templates": [{"id": "r", "ref": "./r.yaml"}]}}],
        }
    }
    out = rebase_file_refs(doc, tmp_path / "a", tmp_path / "b")["spec"]
    assert out["tools"][0]["ref"] == "../a/t.tool.yaml" and out["skills"][0]["ref"] == "../a/s"
    assert out["system_plugins"][0]["subagents"]["templates"][0]["ref"] == "../a/r.yaml"
    assert out["governance"][0]["gov"]["ref"] == "./not-a-file"


def test_an_overlay_ref_is_not_searched_in_the_folders_above_the_overlay(tmp_path: Path) -> None:
    # kills: `_read_from` probing every parent folder and picking a file the overlay's own folder does not hold
    from mas.ctl.compile_refs import _read_from

    (tmp_path / ".git").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/x.tool.yaml").write_text("x")
    (tmp_path / "ov/deep").mkdir(parents=True)
    assert _read_from("./tools/x.tool.yaml", tmp_path / "ov/deep") is None
    assert _read_from("../../tools/x.tool.yaml", tmp_path / "ov/deep") == (tmp_path / "tools/x.tool.yaml").resolve()
    assert _read_from("../../../../../../etc/hosts", tmp_path / "ov/deep") is None


def test_compose_leaves_no_overlay_tag_in_what_it_builds(tmp_path: Path) -> None:
    # kills: the private `_overlay_dir` mark of an overlay tool ref surviving into a composed run
    from mas.ctl.compose.runner import ComposeRequest, compose_run

    mas = _project(tmp_path)
    _write(tmp_path / "ovtools/extra.tool.yaml", _TOOL % ("extra", "extra"))
    _write(tmp_path / "ovtools/extra_tool.py", "class T: pass\n")
    overlay = _write(
        tmp_path / "overlays/add.yaml",
        "apiVersion: mas/v1\nkind: Overlay\nmetadata: {name: add}\nspec:\n  target: {kind: Agent, name: b}\n"
        "  patch:\n    tools:\n      $op:\n        add:\n          - ref: ../ovtools/extra.tool.yaml\n",
    )
    result = compose_run(ComposeRequest(manifest=mas, workspace_root=tmp_path, overlay_paths=[overlay], validate=False))
    assert "_overlay_dir" not in repr(result.mas_config)


# The resolved limits a model row and the trimmer carry are filled at compile time from the model catalog; a run fills
# them later from the same accessors, after the infra model mappings. Everything else must be identical.
_FILLED_LATER = ("context_window", "on_truncation")


def _strip_filled_later(agent: dict) -> dict:
    agent = copy.deepcopy(agent)
    for row in agent["spec"].get("models") or []:
        for key in _FILLED_LATER:
            row.pop(key, None)
    trimmer = (agent["spec"].get("context_manager") or {}).get("params", {}).get("trimmer")
    if isinstance(trimmer, dict):
        trimmer.pop("max_tokens", None)
    return agent


def _run_agents(mas: Path, overlays: list[Path], root: Path) -> dict[str, dict]:
    """Each agent as a run builds it (the bind the session loads), not as `compile` prints it."""
    from mas.ctl.compose.runner import ComposeRequest, compose_run
    from mas.ctl.executor.mas_session import load_agent_manifest_from_bind

    result = compose_run(
        ComposeRequest(
            manifest=mas, overlay_paths=overlays, validate=False, infra_refs=["standard:openai"], workspace_root=root
        )
    )
    return {
        agent.agent_id: load_agent_manifest_from_bind(result.bind, agent.agent_id, resolved_infra=result.resolved_infra)
        for agent in result.bind.agents
    }


def test_a_compiled_agent_is_the_agent_a_run_builds() -> None:
    overlays = [TUTORIAL_2 / "overlays/linear.yaml"]
    compiled = compile_manifest(TUTORIAL_2 / "mas.yaml", overlays, validate=False)
    run = _run_agents(TUTORIAL_2 / "mas.yaml", overlays, TUTORIAL_2)
    assert set(run) == set(compiled.agent_ids)
    for agent_id in compiled.agent_ids:
        assert _strip_filled_later(compiled.agents[agent_id]) == _strip_filled_later(run[agent_id]), agent_id
        assert "agency" not in compiled.agents[agent_id]["spec"], agent_id
        for key in _FILLED_LATER:  # where the run has already resolved a limit, it is the value compile wrote
            for mine, theirs in zip(
                compiled.agents[agent_id]["spec"]["models"], run[agent_id]["spec"]["models"], strict=True
            ):
                assert mine.get(key) == theirs.get(key, mine.get(key)), (agent_id, key)


def test_an_agent_without_a_model_gets_the_one_its_mas_names(tmp_path: Path) -> None:
    (tmp_path / "agents").mkdir()
    for name, models in (("plain", ""), ("own", "  models:\n    - {id: main, model: gpt-4o}\n")):
        (tmp_path / f"agents/{name}.yaml").write_text(
            f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {name}}}\nspec:\n  description: d\n{models}"
        )
    mas = tmp_path / "mas.yaml"
    mas.write_text(
        "apiVersion: mas/v1\nkind: MAS\nmetadata: {name: team}\nintent: {summary: s}\nspec:\n"
        "  models:\n    - {id: main, model: gpt-4o-mini}\n"
        "  agency:\n    agents:\n      - {id: plain, ref: agents/plain.yaml}\n      - {id: own, ref: agents/own.yaml}\n"
        "  workflow:\n    entry: plain\n    nodes:\n      - {id: plain, delegates_to: [own]}\n      - {id: own}\n"
    )
    compiled = compile_manifest(mas, [], validate=False)
    rows = {aid: compiled.agents[aid]["spec"]["models"][0] for aid in compiled.agent_ids}
    assert rows["plain"]["model"] == "gpt-4o-mini"  # from the MAS
    assert rows["own"]["model"] == "gpt-4o"  # its own wins
    assert rows["plain"]["context_window"]  # limits are resolved for the inherited model
    run = _run_agents(mas, [], tmp_path)
    for agent_id in compiled.agent_ids:
        assert compiled.agents[agent_id]["spec"]["communication"] == run[agent_id]["spec"]["communication"]


def test_compile_writes_the_cache_facts_a_run_decides_on():
    from mas.library.standard.lib.llm.model_data import default_model_data
    from mas.library.standard.lib.llm.request import sampling_settings_from_entry
    from mas.library.standard.plugins.llm.http_protocol import cache_breakpoints

    row = _compiled_row({"id": "main", "model": "us.anthropic.claude-sonnet-4-5-20250929-v1:0"})
    record = row["model_data"]
    assert record["data_version"] == default_model_data().version and record["mode"] == "explicit"
    assert record["prompt_cache_breakpoints"] == {"system": True, "tools": True, "messages": 2}
    assert record["decided_by"] == "model data"
    sampling = sampling_settings_from_entry(row).to_spec_dict()
    assert cache_breakpoints(sampling, row["model"], default_unknown=False) == (True, True, 2)  # what the run places

    refused = _compiled_row({"id": "main", "model": "gpt-4o"})
    assert refused["model_data"]["prompt_cache_breakpoints"] is False
    assert "prompt_cache_breakpoints" not in refused  # the decision is in the record, not a value on the row

    mine = _compiled_row({"id": "main", "model": "claude-sonnet-4-5", "prompt_cache_breakpoints": False})
    assert mine["model_data"]["decided_by"] == "spec.models[].prompt_cache_breakpoints"
    assert mine["prompt_cache_breakpoints"] is False
    assert "model_data" not in _compiled_row({"id": "main", "model": "any"})  # chosen later: nothing to say yet

    unknown = _compiled_row({"id": "main", "model": "no-source-knows-this-model"})["model_data"]
    assert unknown["decided_by"] == "protocol default" and "prompt_cache_breakpoints" not in unknown


def test_a_compiled_row_that_validates_may_carry_the_record():
    agent = _agent({"id": "main", "model": "claude-sonnet-4-5"})
    agent["spec"]["description"] = "d"
    doc = fill_agent_defaults(agent)
    assert doc["spec"]["models"][0]["model_data"]["decided_by"] == "model data"
    assert validate_data(doc, kind="agent").ok


def test_an_old_compiled_agent_with_agency_still_validates() -> None:
    """Older mas-ctl wrote the roster into each compiled agent; the schema still accepts it (deprecated, ignored)."""
    doc = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "old"},
        "spec": {"description": "old", "agency": {"agents": [{"id": "old"}, {"id": "other"}]}},
    }
    assert validate_data(doc, kind="agent").ok
