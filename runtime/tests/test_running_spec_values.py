#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A plugin changes a running-spec value only where it declared it, one revision at a time, after the check."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from mas.library.standard.plugins.engine.live import LiveLlmEngine
from mas.runtime.contracts.control import ControlDenied
from mas.runtime.registry import register_plugin, unregister_plugin
from mas.runtime.session import SpecRejected
from test_spec_revision import _manager_with_session

EFFORT = ".agent.spec.models[main].reasoning.effort"
MANIFEST = {
    "name": "agent",
    "spec": {"models": [{"id": "main", "model": "unlisted-model", "reasoning": {"effort": "low"}}]},
}


class _Pattern:
    pass


@contextmanager
def _plugin(name: str, **attributes: object) -> Iterator[None]:
    urn = f"mas.test.{name}"
    register_plugin(urn, _Pattern, shortcuts=[name], attributes={"plugin_type": "design_pattern", **attributes})
    try:
        yield
    finally:
        unregister_plugin(urn)


def _effort(manager, session_id: str = "s1") -> object:
    spec = manager.spec_log.current_spec(session_id)
    return spec["models"][0]["reasoning"].get("effort")


def test_a_declared_writer_changes_the_value_in_one_revision() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    before = manager.spec_log.latest(sid).revision
    with _plugin("planner", effects={"writes": [".agent.spec.models[*].reasoning.effort"]}):
        control = manager.plugin_control(sid, "design_pattern", "planner")
        rev = control.set_spec_values(sid, changes={EFFORT: "high"}, reason="plan step")
    assert rev == before + 1 and _effort(manager) == "high"
    assert manager.spec_log.latest(sid).actor == "design_pattern:planner"


def test_a_plugin_that_declared_nothing_is_refused_and_nothing_is_written() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    before = manager.spec_log.latest(sid).revision
    with _plugin("quiet"), _plugin("other", effects={"writes": [".agent.spec.models[other].reasoning.effort"]}):
        for name in ("quiet", "other"):
            with pytest.raises(ControlDenied, match="did not declare"):
                manager.plugin_control(sid, "design_pattern", name).set_spec_values(
                    sid, changes={EFFORT: "high"}, reason="x"
                )
    assert manager.spec_log.latest(sid).revision == before and _effort(manager) == "low"


def test_the_writer_handle_has_no_other_method() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    with _plugin("planner", effects={"writes": [".agent.spec.models[*].reasoning.effort"]}):
        control = manager.plugin_control(sid, "design_pattern", "planner")
        with pytest.raises(ControlDenied):
            control.disable_tool(sid, name="lookup", reason="x")


def test_any_spec_element_can_change_when_declared_and_read() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    with _plugin("tuner", effects={"writes": [".agent.spec.models[*].temperature"]}):
        manager.plugin_control(sid, "design_pattern", "tuner").set_spec_values(
            sid, changes={".agent.spec.models[main].temperature": 0.2}, reason="cool down"
        )
    assert manager.spec_log.current_spec(sid)["models"][0]["temperature"] == 0.2


def test_a_value_that_breaks_the_agent_schema_is_rejected() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    before = manager.spec_log.latest(sid).revision
    with _plugin("tuner", effects={"writes": [".agent.spec.models[*].top_p"]}):
        with pytest.raises(SpecRejected, match="top_p"):
            manager.plugin_control(sid, "design_pattern", "tuner").set_spec_values(
                sid, changes={".agent.spec.models[main].top_p": "wide"}, reason="x"
            )
    assert manager.spec_log.latest(sid).revision == before


def test_a_path_nobody_reads_is_rejected_instead_of_silently_ignored() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    with _plugin("writer", effects={"writes": [".agent.spec.description"]}):
        with pytest.raises(SpecRejected, match="no plugin declares it reads"):
            manager.plugin_control(sid, "design_pattern", "writer").set_spec_values(
                sid, changes={".agent.spec.description": "new words"}, reason="x"
            )
    with (
        _plugin("writer", effects={"writes": [".agent.spec.description"]}),
        _plugin("reader", effects={"reads": [".agent.spec.description"]}),
    ):
        manager.plugin_control(sid, "design_pattern", "writer").set_spec_values(
            sid, changes={".agent.spec.description": "new words"}, reason="x"
        )
    assert manager.spec_log.current_spec(sid)["description"] == "new words"


def test_a_manifest_with_a_typo_is_refused_when_the_plugin_attaches() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    with _plugin("typo", effects={"writes": [".agent.spec.models[*].temprature"]}):
        with pytest.raises(ValueError, match="does not declare"):
            manager.plugin_control(sid, "design_pattern", "typo")


def test_a_typo_in_a_path_of_a_call_is_rejected() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    with _plugin("wide", effects={"writes": [".agent.spec.models"]}):
        control = manager.plugin_control(sid, "design_pattern", "wide")
        for path in (".agent.spec.models[main].temprature", ".agent.spec.models[nope].temperature"):
            with pytest.raises(SpecRejected):
                control.set_spec_values(sid, changes={path: 0.1}, reason="x")


def test_an_invalid_value_is_rejected_and_never_becomes_a_revision() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    before = manager.spec_log.latest(sid).revision
    with _plugin("planner", effects={"writes": [".agent.spec.models[*].reasoning.effort"]}):
        with pytest.raises(SpecRejected, match="not one of"):
            manager.plugin_control(sid, "design_pattern", "planner").set_spec_values(
                sid, changes={EFFORT: "hgih"}, reason="typo"
            )
    assert manager.spec_log.latest(sid).revision == before and _effort(manager) == "low"


def test_several_values_change_together_or_not_at_all() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    both = {EFFORT: "high", ".agent.spec.models[main].reasoning.budget_tokens": 2048}
    writes = [".agent.spec.models[*].reasoning.effort", ".agent.spec.models[*].reasoning.budget_tokens"]
    with _plugin("planner", effects={"writes": writes}):
        control = manager.plugin_control(sid, "design_pattern", "planner")
        before = manager.spec_log.latest(sid).revision
        control.set_spec_values(sid, changes=both, reason="both")
        assert manager.spec_log.latest(sid).revision == before + 1
        spec = manager.spec_log.current_spec(sid)
        assert spec["models"][0]["reasoning"] == {"effort": "high", "budget_tokens": 2048}
        with pytest.raises(SpecRejected):
            control.set_spec_values(
                sid, changes={EFFORT: "low", ".agent.spec.models[main].reasoning.budget_tokens": 0}, reason="bad"
            )
    assert manager.spec_log.latest(sid).revision == before + 1
    assert manager.spec_log.current_spec(sid)["models"][0]["reasoning"]["effort"] == "high"


def test_the_engine_reads_the_changed_value_on_its_next_call_and_not_before() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    session = manager.get(sid) if hasattr(manager, "get") else None
    ctx = session.instance.driver.ctx
    engine = LiveLlmEngine(manifest=MANIFEST, model="unlisted-model", ctx=ctx)
    assert engine.reasoning.effort == "low"
    engine._refresh_live_settings()
    assert engine.reasoning.effort == "low"
    with _plugin("planner", effects={"writes": [".agent.spec.models[*].reasoning.effort"]}):
        manager.plugin_control(sid, "design_pattern", "planner").set_spec_values(
            sid, changes={EFFORT: "high"}, reason="x"
        )
    assert engine.reasoning.effort == "low"  # a call in progress keeps what it started with
    engine._refresh_live_settings()
    assert engine.reasoning.effort == "high" and engine.reasoning_effort == "high"


def test_the_engine_takes_a_changed_temperature_and_every_other_model_setting() -> None:
    manifest = {
        "spec": {
            "models": [{"id": "main", "model": "unlisted-model", "temperature": 0.7, "top_p": 0.9, "max_tokens": 50}]
        }
    }
    manager, sid = _manager_with_session(manifest)
    ctx = manager.get(sid).instance.driver.ctx
    engine = LiveLlmEngine(manifest=manifest, model="unlisted-model", ctx=ctx)
    assert (engine.temperature, engine.sampling.values["top_p"], engine.max_tokens) == (0.7, 0.9, 50)
    changes = {
        ".agent.spec.models[main].temperature": 0.1,
        ".agent.spec.models[main].top_p": 0.5,
        ".agent.spec.models[main].max_tokens": 80,
    }
    with _plugin(
        "tuner",
        effects={
            "writes": [
                ".agent.spec.models[*].temperature",
                ".agent.spec.models[*].top_p",
                ".agent.spec.models[*].max_tokens",
            ]
        },
    ):
        manager.plugin_control(sid, "design_pattern", "tuner").set_spec_values(sid, changes=changes, reason="x")
    engine._refresh_live_settings()
    assert (engine.temperature, engine.sampling.values["top_p"], engine.max_tokens) == (0.1, 0.5, 80)


def test_a_setting_the_constructor_fixed_is_not_replaced_by_the_spec() -> None:
    manifest = {"spec": {"models": [{"id": "main", "model": "unlisted-model", "temperature": 0.7}]}}
    manager, sid = _manager_with_session(manifest)
    ctx = manager.get(sid).instance.driver.ctx
    engine = LiveLlmEngine(manifest=manifest, model="unlisted-model", ctx=ctx, temperature=0.3)
    with _plugin("tuner", effects={"writes": [".agent.spec.models[*].temperature"]}):
        manager.plugin_control(sid, "design_pattern", "tuner").set_spec_values(
            sid, changes={".agent.spec.models[main].temperature": 0.1}, reason="x"
        )
    engine._refresh_live_settings()
    assert engine.temperature == 0.3


def test_the_engine_follows_the_content_hash_not_the_revision_number() -> None:
    manager, sid = _manager_with_session(MANIFEST)
    ctx = manager.get(sid).instance.driver.ctx
    engine = LiveLlmEngine(manifest=MANIFEST, model="unlisted-model", ctx=ctx)
    engine._refresh_live_settings()
    log = manager.spec_log
    head = log.latest(sid)
    engine._settings_hash = "another-spec"  # the engine last read a spec with another content at this very revision
    engine._refresh_live_settings()
    assert engine._settings_hash == head.content_hash


def test_every_declared_path_in_the_shipped_library_rows_is_a_spec_element() -> None:
    from mas.ctl.session.live_change import manifest_findings
    from mas.runtime.registry import get_registry

    findings = []
    for entry in get_registry().all_entries():
        findings.extend(manifest_findings(entry.attributes, plugin=entry.urn))
    assert findings == []
