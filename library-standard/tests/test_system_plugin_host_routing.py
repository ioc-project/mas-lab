#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""BoundSystemPlugins routes a tool call to the plugin that owns it and carries every plugin's state."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mas.library.standard.lib.system_plugin_host import Bound, BoundSystemPlugins, SystemPluginDispatcher
from mas.runtime.contracts.tool_provider import ManifestToolLoadError
from mas.runtime.system_plugins.contract import CallContext, SystemPluginBase, ToolDefinition, UnknownSystemToolError


class Echo(SystemPluginBase):
    def __init__(self, *names: str, dynamic: str = "") -> None:
        self.names = names
        self.dynamic = dynamic
        self.closed: list[object] = []

    def tools(self, ctx: Any | None = None):
        return [ToolDefinition(name=n, description=f"{n} tool") for n in (*self.names, "")]

    def claims(self, tool, *, state, ctx=None):
        return tool == self.dynamic or super().claims(tool, state=state, ctx=ctx)

    def call(self, tool, args, *, state, context):
        return {"tool": tool, "args": dict(args), "state": state, "apis": context.apis, "user": context.user}

    def close(self, state):
        self.closed.append(state)

    def snapshot(self, state):
        return {"s": state}

    def restore(self, snapshot):
        return snapshot["s"]


def bound(name: str, plugin: Echo, state: object = 0, capability: str = "") -> Bound:
    return Bound(
        name=name, urn=f"urn:{name}", plugin=plugin, state=state, settings={}, capability=capability, apis=f"api-{name}"
    )


def test_tools_are_advertised_once_and_a_duplicate_owner_is_refused():
    host = BoundSystemPlugins()
    host.add(bound("a", Echo("t1", "t2")))
    host.add(bound("b", Echo("t2x")))
    assert host.tool_names() == {"t1", "t2", "t2x"}
    assert [d["name"] for d in host.advertise()] == ["t1", "t2", "t2x"]
    with pytest.raises(ManifestToolLoadError, match="both expose tool 't1'"):
        host.add(bound("c", Echo("t1")))
    host.add(bound("a", Echo("t1")))  # the same plugin urn again is not a conflict
    seen = BoundSystemPlugins()
    seen.add(bound("a", Echo("same")))
    seen.add(bound("a", Echo("same")))
    assert [d["name"] for d in seen.advertise()] == ["same"]


def test_calls_go_to_the_owner_with_its_state_and_apis():
    host = BoundSystemPlugins()
    host.add(bound("a", Echo("t1"), state="sa"))
    host.add(bound("b", Echo("t2", dynamic="late"), state="sb"))
    result = asyncio.run(host.acall("t1", {"x": 1}, context=CallContext(user="u")))
    assert result == {"tool": "t1", "args": {"x": 1}, "state": "sa", "apis": "api-a", "user": "u"}
    assert asyncio.run(host.acall("late", None))["state"] == "sb"  # claimed by the plugin, not by a listed name
    assert host.claims("late") and host.claims("t2") and not host.claims("zzz")
    with pytest.raises(UnknownSystemToolError):
        asyncio.run(host.acall("zzz", {}))


def test_snapshot_restore_close_and_capability_lookup():
    first, second = Echo("t1"), Echo("t2")
    host = BoundSystemPlugins()
    host.add(bound("a", first, state=1, capability="cap-a"))
    host.add(bound("b", second, state=2))
    assert host.snapshot() == {"urn:a": {"s": 1}, "urn:b": {"s": 2}}
    host.restore({"urn:a": {"s": 10}, "urn:b": "not a mapping"})
    assert [row.state for row in host] == [10, 2]
    assert host.state_for_capability("cap-a") == 10
    assert host.state_for_capability("nothing") is None
    host.close()
    assert first.closed == [10] and second.closed == [2]


def test_engine_dispatcher_builds_the_call_context():
    host = BoundSystemPlugins()
    host.add(bound("a", Echo("t1")))
    dispatcher = host.engine_tool_contract()
    assert isinstance(dispatcher, SystemPluginDispatcher)

    class Ctx:
        user = "ctx-user"

    assert dispatcher.claims("t1", ctx=Ctx()) and not dispatcher.claims("nope")
    out = asyncio.run(dispatcher.acall("t1", {"k": 2}, ctx=Ctx(), correlation_id=4, caller_call_id="c1", extra=True))
    assert out["user"] == "ctx-user" and out["args"] == {"k": 2}
    explicit = asyncio.run(dispatcher.acall("t1", {}, user="bob"))
    assert explicit["user"] == "bob"
