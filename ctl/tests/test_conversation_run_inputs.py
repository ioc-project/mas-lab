#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A new conversation of an agent carries the run's dataset fixtures and overlay params."""

from types import SimpleNamespace

from mas.ctl.session.bootstrap import _carry_run_inputs


def _instance(**ctx):
    return SimpleNamespace(driver=SimpleNamespace(ctx=SimpleNamespace(**ctx)))


def test_child_gets_the_parents_fixtures_and_params():
    fixtures = {"by_tool": {"*": {"scenario": "s"}}}
    parent = _instance(tool_fixtures=fixtures, runtime_params={"briefing_fixture": "f.yaml"})
    child = _instance(tool_fixtures=None, runtime_params=None)
    _carry_run_inputs(parent, child)
    assert child.driver.ctx.tool_fixtures is fixtures
    assert child.driver.ctx.runtime_params == {"briefing_fixture": "f.yaml"}
    child.driver.ctx.runtime_params["x"] = 1
    assert "x" not in parent.driver.ctx.runtime_params


def test_child_keeps_its_own_values():
    parent = _instance(tool_fixtures={"by_tool": {}}, runtime_params={"a": 1})
    child = _instance(tool_fixtures={"by_tool": {"t": 1}}, runtime_params={"b": 2})
    _carry_run_inputs(parent, child)
    assert child.driver.ctx.tool_fixtures == {"by_tool": {"t": 1}}
    assert child.driver.ctx.runtime_params == {"b": 2}


def test_parent_without_inputs_changes_nothing():
    child = _instance(tool_fixtures=None, runtime_params=None)
    _carry_run_inputs(_instance(), child)
    _carry_run_inputs(SimpleNamespace(), child)
    assert child.driver.ctx.tool_fixtures is None and child.driver.ctx.runtime_params is None
