#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a restored checkpoint puts back, for the plugins that keep state: group inboxes and channels, semantic
memory, tool maps added late, the maps of a stack, wallets bound after they were registered."""

from __future__ import annotations

import asyncio
import gc
import time

import pytest
from mas.library.standard.lib.identity import holders, permits
from mas.library.standard.lib.identity.caller import Caller
from mas.library.standard.lib.identity.contract import Evidence
from mas.library.standard.plugins.agentcomm.local_group import LocalGroupAgentComm, LocalGroupFabric
from mas.library.standard.plugins.agentcomm.stack import StackAgentComm
from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
from mas.library.standard.plugins.system_tools.identity import IdentityPlugin
from mas.library.standard.plugins.tools.local import LocalToolProvider
from mas.library.standard.testing.identity_scripted import Scripted
from mas.runtime.driver.mocks import AutoCtxAssembler
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.state.registry import StateRegistry
from mas.runtime.system_plugins import CallContext, SessionContext


def _ack(task: str, **_kw: object) -> str:
    return f"ack:{task}"


def _pair() -> tuple[LocalGroupFabric, LocalGroupAgentComm, LocalGroupAgentComm]:
    fabric = LocalGroupFabric(deterministic=True, history_limit=100, inbox_limit=100)
    a = LocalGroupAgentComm(name="acme/lab/mas/a", fabric=fabric, on_request=_ack)
    b = LocalGroupAgentComm(name="acme/lab/mas/b", fabric=fabric, on_request=_ack)
    a.start()
    b.start()
    return fabric, a, b


def test_a_load_puts_the_inbox_and_the_channels_back_and_a_backtrack_leaves_the_live_inbox() -> None:
    _, a, b = _pair()
    config = KernelConfig(agent_id="desk")
    a.declare_state(config.state, agent_id="desk")
    a.create_channel("room", members=["b"])
    a.publish("room", "hello")
    b.publish("room", "queued for a")
    blob = config.state.snapshot()

    fresh_fabric, a2, _ = _pair()
    config2 = KernelConfig(agent_id="desk")
    a2.declare_state(config2.state, agent_id="desk")
    config2.state.restore(blob, in_process=False)  # a load: a new process takes the checkpoint
    assert [key for key in fresh_fabric.channels if fresh_fabric.channels[key].moderator == a2.name]
    assert len(a2._inbox) == len(a._inbox) > 0

    a._inbox.clear()
    a._inbox.append({"id": "live"})
    config.state.restore(blob, in_process=True)  # a backtrack of the session that took the checkpoint
    assert [item.get("id") for item in a._inbox] == ["live"]


def test_a_stack_hands_the_registry_to_the_layers_that_keep_state() -> None:
    _, a, _ = _pair()
    stack = StackAgentComm(layers=[a])
    registry = StateRegistry()
    stack.declare_state(registry, agent_id="desk")
    assert registry.snapshot()  # the link's map is declared


def test_semantic_memory_comes_back_from_a_checkpoint() -> None:
    plugin = SemanticMemoryPlugin()
    plugin.agent_id = "desk"
    config = KernelConfig(agent_id="desk")
    plugin.declare_into(config.state, agent_id="desk", kind="memory")
    plugin.index_document("notes", "the quick brown fox jumps over the lazy dog " * 5, doc_id="d1")
    blob = config.state.snapshot()

    other = SemanticMemoryPlugin()
    other.agent_id = "desk"
    config2 = KernelConfig(agent_id="desk")
    other.declare_into(config2.state, agent_id="desk", kind="memory")
    config2.state.restore(blob, in_process=False)
    assert other.search("quick brown fox")
    # restoring again replaces the rows instead of adding to them
    found = len(other.search("quick brown fox"))
    config2.state.restore(blob, in_process=False)
    assert len(other.search("quick brown fox")) == found  # the rows are replaced, not added to


def test_a_tool_added_after_the_registry_was_handed_over_declares_its_map() -> None:
    from dataclasses import dataclass

    from mas.runtime.state import PluginState, state_field
    from mas.runtime.state.fields import Stateful

    @dataclass
    class Used(PluginState):
        n: int = state_field(0)

    class Tool(Stateful):
        plugin_id = "late"

        def __init__(self) -> None:
            self.state = Used()

    provider = LocalToolProvider()
    config = KernelConfig(agent_id="desk")
    provider.declare_tools(config.state, agent_id="desk")
    provider._add_instance(Tool(), {"name": "late-tool"})
    assert "desk/late/late-tool" in config.state.snapshot()


@pytest.fixture
def _clean_holders():
    holders.reset()
    yield
    holders.reset()


def test_wallets_registered_before_the_registry_is_bound_are_declared_into_it(_clean_holders) -> None:
    mine = Caller("rec", Scripted([Evidence(headers={}, valid_until=time.time() + 1000.0)], repeat_last=True))
    holders.register("desk", "rec", mine, "run-1")
    registry = StateRegistry()
    holders.bind_state("run-1", "desk", registry)
    assert registry.snapshot()


def test_an_owner_whose_registry_is_gone_is_forgotten_when_the_next_one_binds(_clean_holders) -> None:
    first = StateRegistry()
    holders.bind_state("run-1", "old", first)
    del first
    gc.collect()
    holders.bind_state("run-1", "new", StateRegistry())
    assert list(holders._BOUND["run-1"]) == ["new"]


def test_the_identity_tool_reads_the_permits_of_the_session_registry_when_the_call_has_one() -> None:
    permits.reset()
    plugin = IdentityPlugin()
    state = plugin.bind(SessionContext(agent_id="desk"))
    ctx = AutoCtxAssembler()
    ctx.state_registry = StateRegistry()
    out = asyncio.run(plugin.acall("identity_revoke", {"identity": "x"}, state=state, context=CallContext(ctx=ctx)))
    assert out == "identity: refused:no_guard"  # no guard decided about this call
