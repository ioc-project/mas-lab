#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Peak memory and CPU time of a run, and the sys_stats record at the end of the run."""

from __future__ import annotations

import subprocess
import sys

import pytest
from mas.library.standard.lib.resources.probe import ProcessResourceProbe, max_rss_mb, total_cpu_s
from mas.runtime.contracts.observability import ObservabilityPlugin
from mas.runtime.driver.obs_sinks import ObsPluginSet

posix = pytest.mark.skipif(sys.platform == "win32", reason="the resource module is POSIX")


@posix
def test_usage_reports_the_process_and_its_children() -> None:
    before = ProcessResourceProbe().usage()
    assert before["rss_peak_mb"] > 0 and before["cpu_s"] >= 0
    subprocess.run([sys.executable, "-c", "x = bytearray(60 * 1024 * 1024); sum(range(2_000_000))"], check=True)
    after = ProcessResourceProbe().usage()
    assert after["children_rss_peak_mb"] >= 60
    assert after["children_cpu_s"] > before["children_cpu_s"]
    assert max_rss_mb(after) >= after["children_rss_peak_mb"]
    assert total_cpu_s(after) >= after["cpu_s"] + after["children_cpu_s"] - 1e-6


def test_usage_is_empty_without_the_resource_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "resource", None)
    assert ProcessResourceProbe().usage() == {}
    assert ProcessResourceProbe().sys_stats() is None
    assert max_rss_mb({}) == 0.0 and total_cpu_s({}) == 0.0


class _Collect(ObservabilityPlugin):
    plugin_id = "collect"

    def __init__(self) -> None:
        self.records: list[dict] = []

    def write_record(self, record: dict) -> None:
        self.records.append(record)


@posix
def test_closing_the_run_hands_nothing_unless_sys_stats_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # Kills: every trace gaining a sys_stats record by default.
    from mas.runtime import hostenv

    monkeypatch.setattr(hostenv, "get", lambda name, default=None: default)
    plugin = _Collect()
    ObsPluginSet(plugins=[plugin]).close()
    assert plugin.records == []


@posix
def test_the_host_can_turn_sys_stats_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime import hostenv

    real = hostenv.get
    monkeypatch.setattr(
        hostenv, "get", lambda name, default=None: "1" if name == "MAS_SYS_STATS" else real(name, default)
    )
    plugin = _Collect()
    ObsPluginSet(plugins=[plugin]).close()
    assert [r["kind"] for r in plugin.records] == ["sys_stats"]


@posix
def test_closing_the_run_hands_a_sys_stats_record_to_every_plugin() -> None:
    plugin = _Collect()
    ObsPluginSet(plugins=[plugin], sys_stats=True).close()
    assert [r["kind"] for r in plugin.records] == ["sys_stats"]
    stats = plugin.records[0]["stats"]
    assert set(stats) == {"rss_peak_mb", "cpu_s", "children_rss_peak_mb", "children_cpu_s"}
    assert stats["rss_peak_mb"] > 0
