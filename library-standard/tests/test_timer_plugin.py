#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``timer`` system plugin: arm, cancel and the limits a model-facing agent can set."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.library.standard.lib.comm.receive_host import ReceiveHost
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.library.standard.plugins.system_tools.timer import TimerPlugin
from mas.runtime.registry.provider_protocol import ManifestToolLoadError
from mas.runtime.system_plugins import CallContext, SessionContext
from mas.runtime.system_plugins.apis import system_plugin_api


def _call(plugin: TimerPlugin, host: object | None, tool: str, **args: object) -> str:
    state = plugin.bind(SessionContext(agent_id="b", session_id="s1"))
    comm = SimpleNamespace(inbox=lambda _a: host) if host is not None else None
    return plugin.call(
        tool,
        args,
        state=state,
        context=CallContext(ctx=SimpleNamespace(agent_comm=comm), apis=system_plugin_api(plugin, {})),
    )


def test_arm_replace_cancel_and_limits() -> None:
    host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
    plugin = TimerPlugin(max_timers=2, max_after_s=100)
    try:
        assert _call(plugin, host, "timer_set", id="a", after_s=50).startswith("armed")
        assert _call(plugin, host, "timer_set", id="a", after_s=60).startswith("armed")  # same id: no new slot
        assert _call(plugin, host, "timer_set", id="b", after_s=60).startswith("armed")
        assert "limit is 2" in _call(plugin, host, "timer_set", id="c", after_s=1)
        assert "over the limit" in _call(plugin, host, "timer_set", id="a", after_s=101)
        assert "after_s must be" in _call(plugin, host, "timer_set", id="a", after_s=-1)
        assert "only arguments" in _call(plugin, host, "timer_set", id="a", after_s=1, extra=1)
        assert _call(plugin, host, "timer_cancel", id="a") == "cancelled"
        assert _call(plugin, host, "timer_cancel", id="a") == "no such timer"
        assert set(host.timers_of("b", "s1")) == {"b"}
    finally:
        host.close()


def test_no_inbox_or_a_receive_api_that_starts_no_turn_is_said_to_the_caller() -> None:
    assert "no inbox" in _call(TimerPlugin(), None, "timer_set", id="a", after_s=1)
    sync = ReceiveHost(SessionTurnMailbox(), server=True)
    assert "starts no turn" in _call(TimerPlugin(), sync, "timer_set", id="a", after_s=1)


def test_an_unknown_setting_is_refused() -> None:
    with pytest.raises(ManifestToolLoadError, match="unknown setting"):
        TimerPlugin(max_timer=1)
