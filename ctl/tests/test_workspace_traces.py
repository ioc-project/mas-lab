#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""config.yaml ``traces:`` sets how events.jsonl is stored."""

from __future__ import annotations

import json

import pytest
from mas.ctl.adapters.obs.config import ObservabilityConfig
from mas.ctl.session.observability import obs_config_to_binding
from mas.ctl.workspace.config import WorkspaceConfig
from mas.runtime.trace_io import is_zstd


def _workspace(tmp_path, text: str):
    (tmp_path / "config.yaml").write_text(text, encoding="utf-8")
    return WorkspaceConfig.load(tmp_path)


def test_default_is_zstd(tmp_path):
    assert _workspace(tmp_path, "paths: {}\n").traces == {"compression": "zstd", "level": 3, "streams": False}


def test_config_chooses_plain_or_a_level(tmp_path):
    assert _workspace(tmp_path, "traces: {compression: none}\n").traces["compression"] == "none"
    assert _workspace(tmp_path, "traces: {level: 9}\n").traces["level"] == 9


def test_unknown_compression_is_refused(tmp_path):
    with pytest.raises(ValueError, match="compression"):
        _ = _workspace(tmp_path, "traces: {compression: gzip}\n").traces


def test_native_sink_gets_the_setting_and_writes_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("traces: {compression: none}\n", encoding="utf-8")
    binding = obs_config_to_binding(ObservabilityConfig(enabled=True, plugins=["native"]))
    assert binding.plugin_configs["native"]["compression"] == "none"

    from mas.library.standard.plugins.observability.native_plugin import NativeObservabilityPlugin

    for setting, zstd in (("none", False), ("zstd", True)):
        binding.plugin_configs["native"]["compression"] = setting
        plugin = NativeObservabilityPlugin.from_binding(binding, base_dir=tmp_path / setting, agent_id="a")
        plugin._fanout.emit({"kind": "tool_call_end", "tool_name": "t"})
        plugin.close()
        assert is_zstd(tmp_path / setting / "traces" / "events.jsonl") is zstd


def test_mas_ctl_trace_dump_gives_back_the_plain_lines(tmp_path):
    from click.testing import CliRunner
    from mas.ctl.cli.commands.trace import trace_group
    from mas.runtime.trace_io import TraceWriter

    path = tmp_path / "events.jsonl"
    records = [{"kind": "k", "messages": [{"role": "user", "content": "x" * 500}]}] * 3
    w = TraceWriter(path)
    for rec in records:
        w.write(rec)
    w.close()
    result = CliRunner().invoke(trace_group, ["dump", str(path)])
    assert result.exit_code == 0
    assert [json.loads(line) for line in result.output.splitlines()] == records
    assert "mas.ref" not in result.output


def test_follow_reads_frames_as_a_live_run_writes_them(tmp_path):
    import threading
    import time

    from mas.runtime.trace_io import TraceWriter, follow_trace

    path = tmp_path / "events.jsonl"
    w = TraceWriter(path)
    big = {"kind": "k", "messages": [{"role": "user", "content": "x" * 500}]}
    w.write(big)
    w.flush()
    got: list[dict] = []

    def reader() -> None:
        for line in follow_trace(path, poll=0.02):
            got.append(json.loads(line))
            if len(got) == 3:
                return

    t = threading.Thread(target=reader, daemon=True)  # test-only thread
    t.start()
    w.write(big)
    w.flush()
    time.sleep(0.2)
    w.write({"kind": "last"})
    w.close()
    t.join(5)
    assert [r["kind"] for r in got] == ["k", "k", "last"] and got[1] == big
