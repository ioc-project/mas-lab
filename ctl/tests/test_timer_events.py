#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A timer is a message from the agent to itself: a pattern waiting for a silent peer can give up."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from mas.ctl.executor.mas_session import make_workflow_send
from mas.ctl.executor.stacks import ChainHandles
from mas.ctl.session.controller import ConversationConfig, SessionController
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.runtime.driver.instance import RuntimeInstance
from mas.runtime.kernel.state import DpState, LifecycleState, ScheduledEgress
from mas.runtime.machines.design_pattern.protocol import DesignPatternPlugin
from mas.runtime.schema.egress import EmitClientResponse
from mas.runtime.schema.ingress import UserInputReceived


class _Display:
    def __init__(self) -> None:
        self.said: list[str] = []

    def on_agent(self, text: str) -> None:
        self.said.append(text)

    def __getattr__(self, _name: str):
        return lambda *args, **kwargs: None


class _WaitsForPeers(DesignPatternPlugin):
    """Opens a vote on a user task; when a message from itself arrives (a timer) with the vote open, it gives up."""

    plugin_id = "waits-for-peers@test"

    def handle_event(self, q, run, event, *, config):
        if q.ctrl != LifecycleState.RUNNING or not isinstance(event, UserInputReceived):
            return []
        if event.sender == "opener" and q.dp_data.get("open"):  # a message from itself: the timer
            q.dp_data["open"] = False
            return [EmitClientResponse(content=f"ABORTED: {event.text}")]
        q.dp_data["open"] = True
        return [EmitClientResponse(content="vote in progress")]

    def on_user_input(self, ctx, event) -> DpState:
        return DpState.IDLE

    def on_context_complete(self, ctx) -> tuple[DpState, ScheduledEgress | None]:
        return DpState.IDLE, None

    def on_evaluate(self, ctx) -> tuple[DpState, ScheduledEgress | None]:
        return DpState.IDLE, None


def _timer_call(host: object, tool: str, **args: object) -> str:
    """The ``timer`` plugin's tool as the engine calls it, for the agent ``opener`` of session ``s1``."""
    from mas.library.standard.plugins.system_tools.timer import TimerPlugin
    from mas.runtime.system_plugins import CallContext, SessionContext
    from mas.runtime.system_plugins.apis import system_plugin_api

    plugin = TimerPlugin()
    state = plugin.bind(SessionContext(agent_id="opener", session_id="s1"))
    ctx = SimpleNamespace(agent_comm=SimpleNamespace(inbox=lambda _agent: host))
    return plugin.call(tool, args, state=state, context=CallContext(ctx=ctx, apis=system_plugin_api(plugin, {})))


def test_a_silent_peer_does_not_leave_the_opener_waiting() -> None:
    display = _Display()
    instance = RuntimeInstance.from_parts()
    instance.kernel.plugin = _WaitsForPeers()
    handles = ChainHandles(turn_wait_s=5)
    run_turn = make_workflow_send(
        SimpleNamespace(instances={"opener": instance}, bus=None),
        display=display,
        verbose=0,
        session_id="s1",
        handles=handles,
    )
    host = handles.inbox_host("opener", run_turn, "s1")
    host.set_plugin("opener", Inbox())
    host.start_worker("opener", "s1")
    controller = SessionController(
        instance=instance,
        display=display,
        agent_id="opener",
        session_id="s1",
        config=ConversationConfig(single_turn=True),
        inbox=True,
    )
    try:
        assert controller.run_turn("pick a date").text == "vote in progress"
        assert "armed" in _timer_call(host, "timer_set", id="deadline-c", after_s=0.05)
        assert not host.async_idle()  # the pending timer holds the run, as a message would
        handles.drain()
        assert display.said[-1] == "ABORTED: deadline-c"
        assert host.async_idle()
    finally:
        handles.close()


_CARD = {"system_plugin": ["timer"], "receive_api": ["inbox", "hybrid"]}


@pytest.fixture
def vote_card() -> Iterator[str]:
    """A design pattern card that arms timers, so it needs an inbox."""
    from mas.runtime.registry import PluginEntry, get_registry

    entry = PluginEntry(urn="mas.dp.vote_test", shortcuts=["vote_test"], attributes={"plugin_type": "design_pattern"})
    entry.attributes["needs"] = _CARD
    get_registry().register(entry)
    yield "vote_test"
    get_registry().unregister(entry.urn)


def _agent(pattern: str, receive: str | None, plugins: list | None = None) -> dict:
    spec: dict = {"description": "x", "design_pattern": {"type": pattern}, "system_plugins": plugins or ["timer"]}
    if receive is not None:
        spec["communication"] = {"receive_api": receive}
    return {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": "opener"}, "spec": spec}


def test_a_library_card_reads_needs_and_refuses_a_malformed_one() -> None:
    from mas.runtime.registry import PluginRegistry
    from mas.runtime.registry.bootstrap import register_manifest_data

    row = {"type": "design_pattern", "name": "n1", "module": "m", "class": "C", "needs": _CARD}
    registry = PluginRegistry()
    register_manifest_data(registry, {"types": ["design_pattern"], "plugins": [row]})
    assert registry.entries_named("n1", "design_pattern")[0].attributes["needs"] == _CARD
    with pytest.raises(ValueError, match="needs maps a plugin type"):
        register_manifest_data(
            PluginRegistry(), {"types": ["design_pattern"], "plugins": [{**row, "needs": {"receive_api": []}}]}
        )


def test_validate_refuses_a_pattern_whose_receive_api_is_not_met(vote_card: str) -> None:
    from mas.ctl.validate import validate_data

    result = validate_data(_agent(vote_card, "on-delegation"), kind="agent", resolve_refs=False)
    (issue,) = [i for i in result.issues if "needs receive_api" in i.message]
    assert not result.ok and issue.level == "error"
    assert "agent 'opener'" in issue.message and "'vote_test'" in issue.message
    assert "inbox or hybrid" in issue.message and "'on-delegation'" in issue.message
    assert validate_data(_agent(vote_card, "hybrid"), kind="agent", resolve_refs=False).ok
    bare = validate_data(_agent(vote_card, "hybrid", ["identity"]), kind="agent", resolve_refs=False)
    (missing,) = [i for i in bare.issues if "needs system_plugin" in i.message]
    assert not bare.ok and "add it to spec.system_plugins" in missing.message
    absent = validate_data(_agent(vote_card, None), kind="agent", resolve_refs=False)  # its MAS may give one
    assert absent.ok and any(i.level == "warning" and "needs receive_api" in i.message for i in absent.issues)


def test_the_run_load_refuses_an_agent_without_the_receive_api_its_pattern_needs(vote_card: str) -> None:
    from mas.ctl.executor.mas_session import _bind_receive
    from mas.ctl.manifest.spec_bindings import SpecBindingError

    with pytest.raises(SpecBindingError, match="agent 'opener': design pattern 'vote_test' needs receive_api"):
        _bind_receive(SimpleNamespace(), "opener", _agent(vote_card, None), "s1")


def test_an_entry_point_without_an_inbox_refuses_the_pattern(vote_card: str) -> None:
    from mas.ctl.manifest.spec_bindings import SpecBindingError
    from mas.runtime.kernel.config import KernelConfig

    instance = RuntimeInstance.from_parts(config=KernelConfig(agent_spec=_agent(vote_card, "inbox")["spec"]))
    with pytest.raises(SpecBindingError, match="gives the agent no inbox"):
        SessionController(instance=instance, display=_Display(), agent_id="opener")  # chat, tui, serve
    SessionController(instance=instance, display=_Display(), agent_id="opener", inbox=True)
