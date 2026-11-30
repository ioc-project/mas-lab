#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A plugin that keeps state costs nothing while it runs: the copy happens when a checkpoint is taken.

The counts are exact and do not depend on a clock.
"""

from __future__ import annotations

import json

import pytest
from mas.library.standard.plugins.agentcomm import local_group
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.memory import memory_semantic
from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.runtime.kernel.config import KernelConfig


def _ack(task: str, **_kw: object) -> str:
    return f"ack:{task}"


def _group(n_peers: int = 1) -> tuple[KernelConfig, LocalGroupAgentComm, LocalGroupAgentComm]:
    fabric = LocalGroupFabric(deterministic=True, history_limit=10_000, inbox_limit=10_000)
    config = KernelConfig(agent_id="desk")
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    b = LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=_ack)
    b.declare_state(config.state, agent_id="desk")
    a.start()
    b.start()
    a.create_channel("room", members=["b"])
    return config, a, b


def test_group_traffic_copies_no_envelope_until_a_checkpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    config, a, b = _group()
    copies = {"n": 0}
    real = local_group._to_wire

    def counting(envelope: dict) -> dict:
        copies["n"] += 1
        return real(envelope)

    monkeypatch.setattr(local_group, "_to_wire", counting)
    for _ in range(300):
        a.publish("room", "x" * 50)
    while b.receive() is not None:
        pass
    assert copies["n"] == 0  # 300 publishes and 300 receives: not one copy of the fabric
    a.publish("room", "last")
    config.state.snapshot()
    assert copies["n"] == 1  # the checkpoint copies what is queued, once


def test_semantic_memory_copies_no_row_until_a_checkpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = SemanticMemoryPlugin()
    plugin.agent_id = "desk"
    config = KernelConfig(agent_id="desk")
    plugin.declare_into(config.state, agent_id="desk", kind="memory")
    exports = {"n": 0}
    real = memory_semantic.SemanticMemoryState.before_snapshot

    def counting(self: memory_semantic.SemanticMemoryState) -> None:
        exports["n"] += 1
        real(self)

    monkeypatch.setattr(memory_semantic.SemanticMemoryState, "before_snapshot", counting)
    for i in range(50):
        plugin.index_document(f"s{i}", f"word{i} " * 20, doc_id=f"d{i}")
        plugin.search(f"word{i}")
    assert exports["n"] == 0
    config.state.snapshot()
    assert exports["n"] == 1


def test_an_envelope_round_trips_exactly_through_json() -> None:
    cases = [
        {
            "id": "00000001",
            "sender": "a",
            "channel": "room",
            "kind": "message",
            "payload": "hi",
            "intent": "publish",
            "headers": {"x": "1"},
            "to": None,
        },
        {
            "sender": "a",
            "task": "t",
            "intent": "task",
            "headers": {},
            "correlation_id": 7,
            "caller_call_id": "",
            "context_id": "",
        },
        {"id": "9", "sender": "a"},  # nothing else: no key appears that was not there
    ]
    for envelope in cases:
        wire = json.loads(json.dumps(local_group._to_wire(envelope)))
        assert local_group._from_wire(wire) == envelope


def test_credential_headers_never_reach_a_checkpoint() -> None:
    envelope = {
        "sender": "a",
        "headers": {"Authorization": "Bearer s3cret", "x-api-key": "k", "traceparent": "00-abc", "Cookie": "c=1"},
    }
    assert local_group._to_wire(envelope)["headers"] == {"traceparent": "00-abc"}


def test_two_tools_of_one_class_each_keep_their_own_state() -> None:
    from dataclasses import dataclass

    from mas.library.standard.plugins.tools.local import LocalToolProvider
    from mas.runtime.state import PluginState, state_field
    from mas.runtime.state.fields import Stateful

    @dataclass
    class Used(PluginState):
        n: int = state_field(0)

    class Tool(Stateful):
        plugin_id = "once"

        def __init__(self) -> None:
            self.state = Used()

    provider = LocalToolProvider()
    first, second = Tool(), Tool()
    provider._add_instance(first, {"name": "first"})
    provider._add_instance(second, {"name": "second"})
    config = KernelConfig(agent_id="desk")
    provider.declare_tools(config.state, agent_id="desk")
    first.state.n = 1
    blob = config.state.snapshot()
    assert blob["desk/once/first"]["n"] == 1 and blob["desk/once/second"]["n"] == 0
