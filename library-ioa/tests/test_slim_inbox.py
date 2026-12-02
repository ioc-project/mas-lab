#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A SLIM request enters the inbox host; it does not skip to _run_turn."""

from __future__ import annotations

from library_ioa.plugins.slim.inbound import SlimInbound


class _HostLink(SlimInbound):
    def __init__(self) -> None:
        self._host = self
        self._run_turn = self._unused
        self.local_agent_id = "b"
        self.session = "s1"
        self.seen: list[str] = []

    def note_received(self) -> None:
        pass

    async def aput(self, env: object, **kwargs: object) -> str:
        del kwargs
        self.seen.append(getattr(env, "body", ""))
        return "from-host"

    def _unused(self, *args: object, **kwargs: object) -> str:
        del args, kwargs
        raise AssertionError("slim inbound skipped the host")


async def test_slim_request_goes_through_the_host() -> None:
    link = _HostLink()
    out = await SlimInbound._handle_request(link, "hi", sender="a", session="s1")
    assert out == "from-host"
    assert link.seen == ["hi"]


async def test_a_bound_slim_link_refuses_a_foreign_session() -> None:
    import pytest
    from mas.runtime.boundary.agentcomm.protocol import AgentCommError

    link = _HostLink()
    link._host = None
    link._run_turn = lambda *args: "ran"
    with pytest.raises(AgentCommError):
        await SlimInbound._handle_request(link, "hi", sender="a", session="s-other")
    assert await SlimInbound._handle_request(link, "hi", sender="a", session="s1") == "ran"
