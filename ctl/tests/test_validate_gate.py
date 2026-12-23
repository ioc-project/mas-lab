#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Every manifest the loaders read goes through the JSON schemas first; later checks see only accepted documents."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from mas.ctl.compile import compile_manifest
from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs
from mas.ctl.validate import validate_data, validate_file

AGENT = {
    "apiVersion": "mas/v1",
    "kind": "Agent",
    "metadata": {"name": "desk"},
    "spec": {"description": "d", "models": [{"model": "gpt-4o-mini"}]},
}


def _write(path: Path, doc: dict) -> Path:
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def test_semantic_checks_wait_for_a_schema_valid_document() -> None:
    doc = {**AGENT, "spec": {**AGENT["spec"], "system_plugins": ["nope"], "bogus": 1}}
    result = validate_data(doc, kind="agent", strict=True, resolve_refs=False)
    assert not result.ok
    assert [i.message for i in result.issues] == ["spec.bogus is not a valid property"]
    del doc["spec"]["bogus"]
    assert any(
        "unknown system plugin" in i.message for i in validate_data(doc, kind="agent", resolve_refs=False).issues
    )


def test_a_non_strict_run_reports_the_schema_errors_as_warnings_and_stops() -> None:
    doc = {**AGENT, "spec": {**AGENT["spec"], "system_plugins": ["nope"], "bogus": 1}}
    result = validate_data(doc, kind="agent", strict=False, resolve_refs=False)
    assert result.ok and [i.level for i in result.issues] == ["warning"]


@pytest.mark.parametrize(
    "spec,hint",
    [
        ({"implementation": {"kind": "python"}}, "use spec.impl"),
        ({"impl": {"module_path": "m", "type": "python"}}, "use spec.impl.kind"),
    ],
)
def test_the_schema_error_keeps_the_hint_for_a_renamed_key(spec: dict, hint: str) -> None:
    tool = {"apiVersion": "mas/v1", "kind": "Tool", "metadata": {"name": "t"}, "spec": {"description": "d", **spec}}
    messages = [i.message for i in validate_data(tool, kind="tool", strict=True).issues]
    assert any(hint in m for m in messages), messages


def test_an_infra_file_the_schema_refuses_is_refused_at_load(tmp_path: Path) -> None:
    doc = {"apiVersion": "infra/v1", "kind": "ToolServerRegistry", "metadata": {"name": "t"}}
    bad = _write(tmp_path / "bad.yaml", {**doc, "spec": {"tool_servers": [{"id": "x"}]}})
    with pytest.raises(InfraResolveError, match="protocol"):
        resolve_infra_refs([str(bad)], anchor=tmp_path)
    good = _write(tmp_path / "good.yaml", {**doc, "spec": {"tool_servers": [{"id": "x", "protocol": "mcp"}]}})
    assert "x" in resolve_infra_refs([str(good)], anchor=tmp_path).tool_server_registry


def test_a_runtime_engine_file_the_schema_refuses_is_refused_at_load(tmp_path: Path) -> None:
    doc = {"apiVersion": "infra/v1", "kind": "RuntimeEngine", "metadata": {"name": "r"}, "spec": {"engine": {"x": 1}}}
    path = _write(tmp_path / "engine.yaml", doc)
    with pytest.raises(InfraResolveError):
        resolve_infra_refs([], runtime_refs=[str(path)], anchor=tmp_path)


def test_an_overlay_is_checked_as_written_before_it_is_normalized(tmp_path: Path) -> None:
    agent = _write(tmp_path / "agent.yaml", AGENT)
    overlay = _write(
        tmp_path / "ov.yaml",
        {
            "apiVersion": "mas/v1",
            "kind": "Overlay",
            "metadata": {"name": "o"},
            "spec": {"target": {"kind": "Agent"}, "patch": {}, "bogus": 1},
        },
    )
    with pytest.raises(ValueError, match="bogus"):
        compile_manifest(agent, overlay_paths=[overlay], fill_defaults=False)
    assert not validate_file(overlay, kind="overlay", strict=True).ok


@pytest.mark.parametrize("field", ["hitl_contract", "user_io_contract"])
def test_a_contract_binding_names_a_type_or_a_ref(field: str) -> None:
    def check(binding: object) -> bool:
        doc = {**AGENT, "spec": {**AGENT["spec"], field: binding}}
        return validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok

    assert check("auto") and check({"type": "auto", "params": {}}) and check({"ref": "./c.py"})
    assert not check({"params": {}}) and not check({"type": ""})


@pytest.mark.parametrize(
    ("spec", "ok"),
    [
        ({"impl": {"module_path": "./tools/t.py"}}, True),
        ({}, False),
        ({"impl": {"module_path": ""}}, False),
        ({"impl": {"module_path": "m", "kind": "grpc"}}, False),
    ],
)
def test_a_tool_manifest_needs_an_implementation_the_schema_accepts(spec: dict, ok: bool) -> None:
    tool = {"apiVersion": "mas/v1", "kind": "Tool", "metadata": {"name": "t"}, "spec": {"description": "d", **spec}}
    assert validate_data(tool, kind="tool", strict=True).ok is ok


@pytest.mark.parametrize(
    "checkpoint",
    [
        {"mode": "unknown"},
        {"triggers": ["not-an-event"]},
        {"every_n_turns": True},
        {"retention": {"mode": "last_n", "n": 0}},
        {"auto_resume_latest": "true"},
        {"portability": "partial"},
        {"storage": "tape"},
        {"storage": {"kind": "disk", "backend": "s3"}},
        {"unexpected": True},
    ],
)
def test_a_malformed_checkpoint_policy_is_refused_by_the_schema(checkpoint: dict) -> None:
    doc = {**AGENT, "spec": {**AGENT["spec"], "checkpoint": checkpoint}}
    assert not validate_data(doc, kind="agent", strict=True, resolve_refs=False).ok


@pytest.mark.parametrize(
    "binding",
    [
        {"params": {"end": "send"}},
        {"params": {"end": {"call": "send", "to": "a2"}}},
        {"params": {"max_turns": 0}},
        {"params": {"max_turns": True}},
        {"params": {"max_s": 0}},
        {"params": {"max_s": float("inf")}},
        {"type": "default", "params": {"next": 1}},
    ],
)
def test_the_agent_schema_refuses_default_turn_end_params_that_do_not_fit(binding: dict) -> None:
    doc = {**AGENT, "spec": {**AGENT["spec"], "turn_end": binding}}
    assert not validate_data(doc, kind="agent", resolve_refs=False).ok


@pytest.mark.parametrize(
    "stanza",
    [
        {"hitl_responder": "x"},
        {"priority": "high"},
        {"backtrack": {"steps": 0}},
        {"backtrack": {"on_cap_reached": "nope"}},
        {"backtrack": {"unknown": 1}},
        {"ingress_plugins": [{"chain": "stop"}]},
        {"ingress_plugins": [{"type": "x", "chain": "sometimes"}]},
        {"ingress_plugins": [{"type": "x", "response_kind": []}]},
    ],
)
def test_the_agent_schema_refuses_a_bad_governance_stanza(stanza: dict) -> None:
    doc = {**AGENT, "spec": {**AGENT["spec"], "governance": [{"sample_governance": stanza}]}}
    assert not validate_data(doc, kind="agent", resolve_refs=False).ok


def _guard(**params) -> dict:
    return {
        "apiVersion": "infra/v1",
        "kind": "InfraMiddleware",
        "metadata": {"name": "guard"},
        "spec": {"layer": "tool_loop_guard", "for": ["tool"], "params": params},
    }


def test_the_tool_loop_guard_params_are_checked() -> None:
    good = _guard(repeat_threshold=2, stop_after=4, window=10, ignore_args=["label"])
    assert validate_data(good, kind="infra", resolve_refs=False).ok
    for bad in ({"window": -1}, {"stop_after": "yes"}, {"ignore_args": "label"}, {"unknown": 1}):
        assert not validate_data(_guard(**bad), kind="infra", resolve_refs=False).ok, bad
