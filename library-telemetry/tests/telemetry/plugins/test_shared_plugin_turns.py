#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One OTel plugin shared by two agents keeps every turn: the opening event of a turn has the turn's session."""

from __future__ import annotations

import asyncio
import collections
import json

import pytest
from mas.library.standard.lib.observability.native.transform import TransformContext
from mas.library.telemetry.plugins.otel_plugin import create_otel_plugin
from mas.runtime.boundary.obs.plugins import ObsPluginSet
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.engine.simulated import SimulatedEngine


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("first_session", ["", "A"])
def test_every_turn_of_every_agent_is_an_agent_call_span(tmp_path, asynchronous, first_session):
    plugin = create_otel_plugin(
        spans_path=tmp_path / "spans.jsonl", converter_profile="raw", app_name="t", context=TransformContext()
    )
    owner = ObsPluginSet(plugins=[plugin])
    instances = []
    for agent in ("reader", "writer"):
        instance = RuntimeInstance.from_parts(engine=SimulatedEngine(llm_next_step=lambda _: "STOP", stop_text=agent))
        instance.driver.agent_id = agent
        owner.subscribe_to(instance.driver.observability, agent_id=agent)
        instance.obs_plugin_set = owner
        owner.begin_run(instance.driver.observability)
        instances.append(instance)
    for i, session in enumerate((first_session, "B", "A")):
        for instance in instances:
            kwargs = {"session_id": session, "turn_id": f"u{i}"}
            if asynchronous:
                asyncio.run(instance.arun_user_text("hello", **kwargs))
            else:
                instance.run_user_text("hello", **kwargs)
    owner.flush()
    owner.close()
    spans = [json.loads(line) for line in (tmp_path / "spans.jsonl").read_text().splitlines() if line.strip()]
    calls = collections.Counter(
        (s.get("attributes") or {}).get("mas.agent.id") for s in spans if s.get("name") == "AgentCall"
    )
    assert calls == {"reader": 3, "writer": 3}
