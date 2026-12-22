#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An A2A link lists the skills of its peer's card and probes it; with ``typed_errors`` its failures are typed."""

from __future__ import annotations

import socket
from typing import Any

import httpx
import pytest
from a2a.client.errors import A2AClientTimeoutError, AgentCardResolutionError
from library_ioa.plugins.a2a.agent_comm import A2AAgentComm
from mas.runtime.contracts.agent_comm import AgentCommError
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import can_list, can_probe

REQ = httpx.Request("POST", "http://peer.invalid/")


class Client:
    def __init__(self, card: Any = None, fail: BaseException | None = None) -> None:
        self.card, self.fail, self.resets, self.fetched = card, fail, 0, []

    async def aget_agent_card(self, *, fresh: bool = False) -> dict[str, Any]:
        self.fetched.append(fresh)
        if self.fail:
            raise self.fail
        return self.card

    async def asend_message(self, *args: Any, **kwargs: Any) -> Any:
        if self.fail:
            raise self.fail
        return {"result": "ok"}

    def reset(self) -> None:
        self.resets += 1

    def close(self) -> None:
        pass


def link(client: Client, **kw: Any) -> A2AAgentComm:
    comm = A2AAgentComm("http://peer.invalid/", **kw)
    comm._client = client
    return comm


CARD = {"skills": [{"id": "plan"}, {"id": "review"}, {"id": "plan"}, {"name": "no id"}]}


async def test_it_lists_the_skills_of_the_peers_card() -> None:
    comm = link(Client(CARD))
    assert can_list(comm) and can_probe(comm)
    assert await comm.listing() == ("plan", "review")
    assert comm._client.fetched == [True]


async def test_a_card_that_cannot_be_read_is_a_typed_unsent_failure() -> None:
    comm = link(Client(fail=AgentCardResolutionError("no card", status_code=404)))
    with pytest.raises(ClassifiedFailure) as raised:
        await comm.listing()
    assert raised.value.sent is False and comm._client.resets == 1
    assert "no card" not in str(raised.value)  # the closed reason, not the peer's text


async def test_probe_never_raises() -> None:
    assert (await link(Client(CARD)).probe()).ok is True
    down = await link(Client(fail=httpx.ConnectError("refused", request=REQ))).probe()
    assert down.ok is False and down.error


async def test_by_default_a_failed_send_is_an_agent_comm_error() -> None:
    comm = link(Client(fail=httpx.ConnectError("refused", request=REQ)))
    with pytest.raises(AgentCommError) as raised:
        await comm.asend("peer", "hi")
    assert not isinstance(raised.value, ClassifiedFailure)


async def test_with_typed_errors_a_send_says_whether_it_left() -> None:
    cases = (
        (AgentCardResolutionError("no card", status_code=503), False, "no card"),
        (httpx.ConnectError("refused", request=REQ), False, "refused"),
        (A2AClientTimeoutError("slow"), True, "slow"),
        (httpx.ReadTimeout("no answer", request=REQ), True, "no answer"),
    )
    for fail, sent, peer_text in cases:
        comm = link(Client(fail=fail), typed_errors=True)
        with pytest.raises(ClassifiedFailure) as raised:
            await comm.asend("peer", "hi")
        assert raised.value.sent is sent, type(fail).__name__
        assert peer_text not in str(raised.value) or isinstance(fail, httpx.HTTPError)
    comm = link(Client(fail=A2AClientTimeoutError("slow")), typed_errors=True)
    with pytest.raises(ClassifiedFailure) as raised:
        await comm.asend("peer", "hi")
    assert raised.value.failure_class is FailureClass.TRANSIENT and raised.value.code == "TIMEOUT"


async def test_a_refused_connection_to_a_closed_port_was_not_sent() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    comm = A2AAgentComm(f"http://127.0.0.1:{port}", typed_errors=True, timeout=2)
    try:
        with pytest.raises(ClassifiedFailure) as raised:
            await comm.asend("peer", "hi")
        assert raised.value.sent is False
        assert (await comm.probe()).ok is False
    finally:
        comm.stop()


async def test_it_lists_agents_for_the_peer_scan_by_the_name_of_the_card() -> None:
    assert await link(Client({"name": "worker", "skills": []})).alist_agents() == ["worker"]
    assert await link(Client({"skills": []})).alist_agents() == []
    with pytest.raises(ClassifiedFailure) as raised:
        await link(Client(fail=httpx.ConnectError("refused", request=REQ))).alist_agents()
    assert raised.value.sent is False


async def test_a_route_stage_asks_for_typed_failures_of_a_link_that_has_them_off() -> None:
    from mas.runtime.reliability.provider_caps import requesting_typed

    comm = link(Client(fail=httpx.ConnectError("refused", request=REQ)))
    with requesting_typed(), pytest.raises(ClassifiedFailure) as raised:
        await comm.asend("peer", "hi")
    assert raised.value.sent is False
    with pytest.raises(AgentCommError) as plain:
        await comm.asend("peer", "hi")
    assert not isinstance(plain.value, ClassifiedFailure)
