#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""post, reply, read_inbox, peek_inbox."""

from __future__ import annotations

import pytest
from mas.library.standard.lib.comm.activation_host import ActivationHost
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.message import bound_envelope, message_envelope
from mas.library.standard.plugins.system_tools.inbox import InboxTools
from mas.runtime.boundary.agentcomm.protocol import AgentCommError


def test_post_refuses_an_undeclared_group() -> None:
    tools = InboxTools(groups={"alerts": ["desk", "alerts"]}, tool_reads=True, agent_id="desk")
    with pytest.raises(AgentCommError, match="not declared"):
        tools.call("post", {"group": "other", "text": "hi"})


def test_post_and_fields_keep_only_namespaced_keys() -> None:
    host = ActivationHost(SessionTurnMailbox(), server=True)
    host.bind("watcher", "s1", lambda text: text)
    tools = InboxTools(host=host, groups={"alerts": ["desk", "watcher"]}, agent_id="desk", session_id="s1")
    assert tools.call("post", {"group": "alerts", "text": "hi", "fields": {"sender": "evil", "x.ring.token": "t"}})
    pending = host.mailbox.queue.peek("s1", agent_id="watcher")
    assert pending
    assert not host.mailbox.queue.peek("s1", agent_id="desk")


def test_read_and_peek() -> None:
    from mas.library.standard.plugins.activation.tool import Tool

    host = ActivationHost(SessionTurnMailbox(), server=True, plugin=Tool())
    env, _ = message_envelope(sender="a", recipient="b", body="held", session="s1", intent="inform")
    host.bind("b", "s1", lambda text: text)
    host.put(env)
    tools = InboxTools(host=host, tool_reads=True, agent_id="b", session_id="s1")
    assert "held" in tools.call("peek_inbox", {})
    assert tools.call("read_inbox", {"n": 1}) == "held"
    assert tools.call("peek_inbox", {}) == ""


def test_inbox_plugin_loads_only_for_a_queueing_activation() -> None:
    from mas.library.standard.plugins.system_tools.inbox import InboxPlugin
    from mas.runtime.system_plugins import SessionContext

    assert not InboxPlugin.should_load({}, {}, session=SessionContext())
    assert not InboxPlugin.should_load({"activation": "on-delegation"}, {}, session=SessionContext())
    assert not InboxPlugin.should_load({"activation": {"type": "on-delegation"}}, {}, session=SessionContext())
    assert InboxPlugin.should_load({"activation": "inbox"}, {}, session=SessionContext())
    assert InboxPlugin.should_load({"activation": {"type": "tool"}}, {}, session=SessionContext())


def test_reply_uses_inbound_sender() -> None:
    class Comm:
        def send(self, dest: str, text: str, **kwargs: object) -> str:
            del kwargs
            return f"{dest}:{text}"

    env, _ = message_envelope(sender="sre", recipient="b", body="q", session="s1")
    tools = InboxTools(comm=Comm(), agent_id="b", session_id="s1")
    with bound_envelope(env):
        assert tools.call("reply", {"text": "ok"}) == "sre:ok"


def test_an_agent_reads_its_own_inbox_through_the_link_that_serves_every_agent() -> None:
    """The in-process link serves all agents; `read_inbox` must reach the calling agent's inbox, not another's."""
    from types import SimpleNamespace

    from mas.library.standard.plugins.activation.tool import Tool

    hosts = {name: ActivationHost(SessionTurnMailbox(), server=True, plugin=Tool()) for name in ("a", "b")}
    for name, host in hosts.items():
        host.bind(name, "s1", lambda text: text)
    env, _ = message_envelope(sender="x", recipient="b", body="for b", session="s1", intent="inform")
    hosts["b"].put(env)
    link = SimpleNamespace(inbox=lambda agent: hosts[agent])
    for agent, expected in (("a", ""), ("b", "for b")):
        tools = InboxTools(tool_reads=True, session_id="s1")
        ctx = SimpleNamespace(agent_comm=link, agent_id=agent, session_id="s1")
        assert tools.call("peek_inbox", {}, ctx=ctx) == expected


def test_a_link_with_one_host_and_no_directory_still_serves_the_inbox_tools() -> None:
    from types import SimpleNamespace

    host = ActivationHost(SessionTurnMailbox(), server=True)
    link = SimpleNamespace(_host=host)
    tools = InboxTools(tool_reads=True, session_id="s1")
    tools.call("peek_inbox", {}, ctx=SimpleNamespace(agent_comm=link, agent_id="a", session_id="s1"))
    assert tools._host is host
