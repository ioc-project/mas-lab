#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The resource_limit governance plugin: no limit unless set; a typed TERMINATE when one is passed."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.resources.probe import ProcessResourceProbe
from mas.library.standard.plugins.governance import resource_limit as rl
from mas.runtime import hostenv
from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.edge.gov_chain import evaluate_egress_at_chokepoint
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision


def _decide(plugin: rl.ResourceLimitPlugin, op: str = "LLM_CALL") -> tuple[GovDecision, str, str]:
    intent = EgressIntentView(op=op, destructive=False, correlation_id=1)
    return evaluate_egress_at_chokepoint(intent, config=KernelConfig(), plugin=plugin)


def _fake_usage(monkeypatch: pytest.MonkeyPatch, **values: float) -> None:
    snap = {"rss_peak_mb": 10.0, "cpu_s": 1.0, "children_rss_peak_mb": 0.0, "children_cpu_s": 0.0, **values}
    monkeypatch.setattr(ProcessResourceProbe, "usage", lambda self: dict(snap))


def test_without_a_limit_every_call_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_usage(monkeypatch, rss_peak_mb=10**6, cpu_s=10**6)
    assert _decide(rl.ResourceLimitPlugin())[0] == GovDecision.ALLOW


def test_peak_memory_over_the_limit_terminates_with_a_typed_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_usage(monkeypatch, rss_peak_mb=300.0)
    decision, plugin_id, reason = _decide(rl.ResourceLimitPlugin(max_rss_mb=200))
    assert decision == GovDecision.TERMINATE and plugin_id == "resource_limit"
    assert reason.startswith(rl.REASON_RSS)
    assert _decide(rl.ResourceLimitPlugin(max_rss_mb=400))[0] == GovDecision.ALLOW


def test_a_child_peak_counts_for_the_memory_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_usage(monkeypatch, children_rss_peak_mb=900.0)
    assert _decide(rl.ResourceLimitPlugin(max_rss_mb=500), "TOOL_CALL")[0] == GovDecision.TERMINATE


def test_cpu_time_is_counted_from_the_plugin_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_usage(monkeypatch, cpu_s=100.0)
    plugin = rl.ResourceLimitPlugin(max_cpu_s=5)  # 100 s were already used when it was created
    assert _decide(plugin)[0] == GovDecision.ALLOW
    _fake_usage(monkeypatch, cpu_s=107.0, children_cpu_s=0.0)
    decision, _, reason = _decide(plugin)
    assert decision == GovDecision.TERMINATE and reason.startswith(rl.REASON_CPU)


def test_other_operations_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_usage(monkeypatch, rss_peak_mb=300.0)
    assert _decide(rl.ResourceLimitPlugin(max_rss_mb=1), "MEMORY_OP")[0] == GovDecision.ALLOW


def test_without_os_numbers_the_run_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ProcessResourceProbe, "usage", lambda self: {})
    assert _decide(rl.ResourceLimitPlugin(max_rss_mb=1))[0] == GovDecision.ALLOW


@pytest.mark.parametrize("bad", [0, -1, True, "5"])
def test_a_limit_must_be_a_positive_number(bad: object) -> None:
    with pytest.raises(ValueError, match="max_rss_mb"):
        rl.ResourceLimitPlugin(max_rss_mb=bad)  # type: ignore[arg-type]


def test_tool_limits_go_to_the_skill_sandbox() -> None:
    plugin = rl.ResourceLimitPlugin(tool_max_cpu_s=7, tool_max_memory_mb=64)
    try:
        assert hostenv.get("MAS_TOOL_CPU_LIMIT_S") == "7.0"
        assert hostenv.get("MAS_TOOL_MEMORY_LIMIT_MB") == "64.0"
    finally:
        plugin.close()
        hostenv.clear_overlay(["MAS_TOOL_CPU_LIMIT_S", "MAS_TOOL_MEMORY_LIMIT_MB"])


def test_one_agents_tool_limits_do_not_outlive_it_or_leak_to_another() -> None:
    # kills: set_overlay that is never cleared: the limits of one agent bound every later agent in the process
    cpu = "MAS_TOOL_CPU_LIMIT_S"
    assert hostenv.get(cpu) is None
    first = rl.ResourceLimitPlugin(tool_max_cpu_s=5)
    second = rl.ResourceLimitPlugin(tool_max_cpu_s=20)
    assert hostenv.get(cpu) == "5.0"  # the lower of the live ones
    first.close()
    assert hostenv.get(cpu) == "20.0"  # the second is still alive and keeps its own
    first.close()  # closing twice changes nothing
    assert hostenv.get(cpu) == "20.0"
    second.close()
    assert hostenv.get(cpu) is None
    third = rl.ResourceLimitPlugin(tool_max_cpu_s=3)
    del third  # collected with its session: the limit goes with it
    assert hostenv.get(cpu) is None
    bare = rl.ResourceLimitPlugin(max_rss_mb=100)
    assert hostenv.get(cpu) is None  # a plugin with no tool limit exports nothing
    bare.close()


def test_the_plugin_is_registered() -> None:
    from mas.runtime.registry import get_registry

    assert get_registry().resolve_by_type("governance", "resource_limit") is not None


def test_a_run_trace_ends_with_the_sys_stats_record(tmp_path) -> None:
    import sys

    from mas.library.standard.lib.observability.emit import JsonlFileEmitter
    from mas.library.standard.lib.observability.trace_io import load_events
    from mas.library.standard.plugins.observability.native_plugin import NativeObservabilityPlugin
    from mas.runtime.driver.obs_sinks import ObsPluginSet

    path = tmp_path / "events.jsonl"
    plugin = NativeObservabilityPlugin(emitters=[JsonlFileEmitter(path)])
    ObsPluginSet(plugins=[plugin], sys_stats=True).close()  # opt-in: it adds a line to every trace
    records = [r for r in load_events(path) if r.get("kind") == "sys_stats"]
    if sys.platform == "win32":
        assert records == []
        return
    assert len(records) == 1 and records[0]["stats"]["rss_peak_mb"] > 0
