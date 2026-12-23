#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Overlay-agent-patch schema unification: fields $ref straight into
agent.schema.yaml instead of re-declaring their shape (see
docs/schemas/runtime/fragments/overlay-agent-patch.schema.yaml)."""

from __future__ import annotations

from pathlib import Path

import yaml
from mas.ctl.validate import validate_file


def _write(tmp_path: Path, patch: dict) -> Path:
    p = tmp_path / "overlay.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "kind": "Overlay",
                "apiVersion": "mas/v1",
                "metadata": {"name": "t"},
                "spec": {"target": {"kind": "Agent"}, "patch": patch},
            }
        ),
        encoding="utf-8",
    )
    return p


def test_working_memory_persistent_patch_validates(tmp_path: Path):
    result = validate_file(_write(tmp_path, {"working_memory": {"persistent": True}}), kind="overlay")
    assert result.ok, result.issues


def test_working_memory_unknown_nested_field_is_rejected(tmp_path: Path):
    result = validate_file(_write(tmp_path, {"working_memory": {"persistent": True, "bogus": 1}}), kind="overlay")
    assert not result.ok


def test_params_patch_validates(tmp_path: Path):
    """params had no base-schema declaration until this fix -- now real."""
    result = validate_file(_write(tmp_path, {"params": {"foo": "bar"}}), kind="overlay")
    assert result.ok, result.issues


def test_memory_is_a_map_of_named_memories(tmp_path: Path):
    """spec.memory is a map name -> {context, tools, lifetime}; the old string, list and types forms are gone."""
    ok = validate_file(
        _write(tmp_path, {"memory": {"facts": {"context": {"top_k": 5}, "tools": {"search": "recall"}}}}),
        kind="overlay",
    )
    assert ok.ok, ok.issues
    for old in (
        "semantic",
        ["semantic"],
        {"types": []},
        {"facts": {"types": []}},
        {"facts": {"context": {"top_k": 0}}},
    ):
        assert not validate_file(_write(tmp_path, {"memory": old}), kind="overlay").ok, old


def test_context_policy_is_rejected_as_dead_field(tmp_path: Path):
    """context_policy had zero consumers anywhere in the repo -- removed."""
    result = validate_file(_write(tmp_path, {"context_policy": {"foo": "bar"}}), kind="overlay")
    assert not result.ok


def test_system_plugins_op_add_validates(tmp_path: Path):
    result = validate_file(
        _write(tmp_path, {"system_plugins": {"$op": {"add": ["request_human_input"]}}}),
        kind="overlay",
    )
    assert result.ok, result.issues


def test_tools_op_remove_wrapper_still_validates(tmp_path: Path):
    """Ops-wrapped fields (list_ops/plugin_list_ops) keep their own dedicated
    fragment -- their overlay-patch shape genuinely differs from the base
    schema's (accepts {"$op": {...}}), so it's not $ref-into-base. tools'
    own {"$op": {"remove": [...]}} is what tools_remove (a separate,
    now-removed attribute) used to duplicate."""
    result = validate_file(_write(tmp_path, {"tools": {"$op": {"remove": ["calculator"]}}}), kind="overlay")
    assert result.ok, result.issues


def test_provider_connection_patch_is_rejected(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {
                "providers": [
                    {
                        "name": "localhost-mcp-tools",
                        "kind": "mcp",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:9001/mcp",
                        "tools": "*",
                    }
                ]
            },
        ),
        kind="overlay",
    )
    assert not result.ok


def test_tools_remove_is_rejected_as_a_removed_field(tmp_path: Path):
    result = validate_file(_write(tmp_path, {"tools_remove": ["calculator"]}), kind="overlay")
    assert not result.ok


def test_provider_claim_patch_is_rejected(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {
                "providers": [
                    {
                        "name": "localhost-mcp-tools",
                        "kind": "mcp",
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:9001/mcp",
                        "tools": ["web-search"],
                    }
                ]
            },
        ),
        kind="overlay",
    )
    assert not result.ok


def test_llm_reasoning_patch_validates(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {"llm": {"reasoning": {"effort": "low", "budget_tokens": 64, "exclude": True}}},
        ),
        kind="overlay",
    )
    assert result.ok, result.issues


def test_models_reasoning_patch_validates(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {
                "models": [
                    {
                        "id": "main",
                        "reasoning": {"effort": "low", "budget_tokens": 64, "exclude": True, "think": True},
                    }
                ]
            },
        ),
        kind="overlay",
    )
    assert result.ok, result.issues


def test_models_sampling_extra_patch_validates(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {
                "models": [
                    {
                        "id": "main",
                        "temperature": 0.2,
                        "min_p": 0.05,
                        "extra": {"chat_template_kwargs": {"enable_thinking": True}},
                    }
                ]
            },
        ),
        kind="overlay",
    )
    assert result.ok, result.issues


def test_llm_reasoning_unknown_field_is_rejected(tmp_path: Path):
    result = validate_file(
        _write(
            tmp_path,
            {"llm": {"reasoning": {"effort": "low", "turbo": True}}},
        ),
        kind="overlay",
    )
    assert not result.ok


def test_an_overlay_can_set_send_and_receive_api_on_one_agent(tmp_path: Path):
    patch = {"communication": {"send_api": ["send", "$add"], "receive_api": {"type": "inbox"}}}
    result = validate_file(_write(tmp_path, patch), kind="overlay")
    assert result.ok, result.issues
    assert not validate_file(_write(tmp_path, {"communication": {"bogus": 1}}), kind="overlay").ok


def _mas_overlay(tmp_path: Path, agents: dict) -> Path:
    p = tmp_path / "mas-overlay.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "kind": "Overlay",
                "apiVersion": "mas/v1",
                "metadata": {"name": "t"},
                "spec": {"target": {"kind": "MAS"}, "patch": {"agents": agents}},
            }
        ),
        encoding="utf-8",
    )
    return p


def test_a_mas_overlay_patches_an_agent_communication_block(tmp_path: Path):
    """``patch.agents.<id>.communication`` (send and receive APIs) validates on a whole MAS Overlay."""
    agents = {"guest": {"communication": {"receive_api": "inbox", "send_api": ["reply", {"type": "send"}]}}}
    result = validate_file(_mas_overlay(tmp_path, agents), kind="overlay")
    assert result.ok, result.issues


def test_a_mas_overlay_rejects_an_unknown_communication_key(tmp_path: Path):
    result = validate_file(_mas_overlay(tmp_path, {"guest": {"communication": {"bogus": 1}}}), kind="overlay")
    assert not result.ok


def test_a_mas_overlay_communication_patch_reaches_the_compiled_agent(tmp_path: Path):
    """Validating is not enough: compiling tutorial 18 with the overlay gives the writer the patched receive API."""
    from mas.ctl.compile import compile_manifest

    root = Path(__file__).resolve().parents[2] / "docs" / "tutorials" / "18-send-and-receive"
    overlay = _mas_overlay(tmp_path, {"writer": {"communication": {"receive_api": "inbox"}}})
    compiled = compile_manifest(root / "mas.yaml", [overlay])
    assert compiled.agents["writer"]["spec"]["communication"]["receive_api"]["type"] == "inbox"


def test_a_mas_overlay_can_patch_an_agent_receive_api(tmp_path: Path):
    """A whole MAS overlay validates with ``communication.receive_api`` on an agent (string or bound plugin)."""
    for receive in ("inbox", {"type": "inbox", "params": {"when_busy": "queue"}}):
        patch = {"agents": {"guest": {"communication": {"receive_api": receive}}}}
        path = tmp_path / "overlay.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "kind": "Overlay",
                    "apiVersion": "mas/v1",
                    "metadata": {"name": "t"},
                    "spec": {"target": {"kind": "MAS"}, "patch": patch},
                }
            ),
            encoding="utf-8",
        )
        result = validate_file(path, kind="overlay")
        assert result.ok, result.issues


def test_an_unquoted_on_key_in_a_state_machine_patch_loads_as_text(tmp_path: Path):
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    doc = safe_yaml_load("states:\n  idle:\n    on: [go]\n    flag: on\n")
    assert doc == {"states": {"idle": {"on": ["go"], "flag": True}}}


def test_turn_end_patch_validates_in_a_mas_overlay_per_agent_patch(tmp_path: Path):
    """A MAS overlay patches an agent's `turn_end` the way an Agent overlay does."""
    overlay = {
        "kind": "Overlay",
        "apiVersion": "mas/v1",
        "metadata": {"name": "t"},
        "spec": {
            "target": {"kind": "MAS"},
            "patch": {"agents": {"db": {"turn_end": {"params": {"max_turns": 3}}}}},
        },
    }
    p = tmp_path / "mas-overlay.yaml"
    p.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    result = validate_file(p, kind="overlay")
    assert result.ok, result.issues
