#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Scenarios that differ only by ``infra_refs`` get different run keys, so no run replays for another."""

from __future__ import annotations

from pathlib import Path

from mas.lab.benchmark.cache.trace_store import compute_run_hash
from mas.lab.benchmark.schedule.run_batch.execute import scenario_infra_identity

_ROW = """apiVersion: infra/v1
kind: ToolServerRegistry
metadata: {{name: tools}}
spec:
  tool_servers:
    - {{id: fares, protocol: mcp, usage: connect, transport: streamable-http, url: "{url}", tools: [pay_fare]}}
"""


class _Prepared:
    infra_refs: list[str] = []

    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self.scenario_infra_refs = mapping


def _key(info: dict | None) -> str:
    config = {"agents": [{"id": "a", "llm_model": "m"}]}
    return compute_run_hash(config, {"inputs": {"user": "hi"}}, "1", 0, {}, infra_info=info)


def test_scenarios_differing_only_by_infra_refs_do_not_share_a_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAS_WORKSPACE_ROOT", str(tmp_path / "ws"))
    experiment = tmp_path / "experiment.yaml"
    experiment.write_text("experiment: {name: x}\n", encoding="utf-8")
    one, two = tmp_path / "one.yaml", tmp_path / "two.yaml"
    one.write_text(_ROW.format(url="http://127.0.0.1:1/mcp"), encoding="utf-8")
    two.write_text(_ROW.format(url="http://127.0.0.1:2/mcp"), encoding="utf-8")
    prepared = _Prepared({"bare": [str(one)], "covered": [str(two)], "same": [str(one)]})

    def info(sid: str, **kw):
        return scenario_infra_identity(sid, prepared=prepared, experiment_yaml=experiment, **kw)

    assert _key(info("bare")) != _key(info("covered"))
    assert _key(info("bare")) == _key(info("same"))  # same refs: the same run may be shared
    assert _key(info("bare", portable=True)) == _key(info("covered", portable=True))  # a portable cache ignores infra

    # The same path with other content is another key: the digest of the file enters it.
    before = _key(info("bare"))
    one.write_text(_ROW.format(url="http://127.0.0.1:3/mcp"), encoding="utf-8")
    assert _key(info("bare")) != before
