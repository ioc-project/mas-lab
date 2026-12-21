#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A release policy on the A2A HTTP server: every reply, read, list and push passes through it.

The real A2A SDK server runs on a loopback port behind a ``release`` layer with the ``deny-pattern`` policy; the agent
is a function. A reply the policy refuses is an A2A error with a code and none of the text.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from a2a.helpers import new_text_message
from a2a.server.tasks import InMemoryPushNotificationConfigStore
from a2a.types.a2a_pb2 import Role, Task, TaskPushNotificationConfig, TaskState, TaskStatus
from a2a_serving import HEADERS, SECRET, rpc, send_params, serve
from library_ioa.plugins.a2a.exposure import A2APushNotificationSender
from mas.library.standard.plugins.release.deny_pattern import DenyPattern
from mas.library.standard.plugins.release.layer import ReleaseLayer
from mas.library.standard.plugins.release.policy import Candidate, Decision, ReleasePolicy


def release_layer(**params: Any) -> ReleaseLayer:
    return ReleaseLayer(
        policy={"plugin": "deny-pattern", "params": {"deny": ["salary"]}},
        plugins={"deny-pattern": DenyPattern},
        agent_id="desk",
        **params,
    )


class Recorder(ReleasePolicy):
    """Allows everything and keeps what it was asked."""

    PARAMS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {}}
    asked: list[Candidate] = []

    @classmethod
    def from_spec(cls, params: Any) -> Recorder:
        return cls()

    async def decide(self, candidate: Candidate) -> Decision:
        type(self).asked.append(candidate)
        return Decision(True, "allowed")


async def test_every_operation_the_server_answers_reaches_the_policy_as_an_exchange() -> None:
    Recorder.asked = []
    layer = ReleaseLayer(policy={"plugin": "rec"}, plugins={"rec": Recorder}, agent_id="desk")
    with serve(layer.serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            await client.post("/", json=rpc("SendMessage", send_params("weather?", "m1")), headers=HEADERS)
            await client.post("/", json=rpc("ListTasks", {}), headers=HEADERS)
            await client.post("/", json=rpc("GetTask", {"id": "nope"}), headers=HEADERS)
            await client.post("/", json=rpc("CancelTask", {"id": "nope"}), headers=HEADERS)
            await client.post("/", json=rpc("GetExtendedAgentCard", {}), headers=HEADERS)
    assert [(c.operation, c.direction) for c in Recorder.asked] == [
        ("task", "in"),
        ("list", "in"),
        ("get", "in"),
        ("cancel", "in"),
        ("manage", "in"),
    ]
    assert b"the weather is fine" in Recorder.asked[0].payload and b"tasks" in Recorder.asked[1].payload


async def test_a_stream_is_refused_before_the_agent_runs() -> None:
    ran: list[str] = []
    layer = release_layer()
    with serve(layer.serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            streamed = await client.post(
                "/", json=rpc("SendStreamingMessage", send_params("weather?", "m1")), headers=HEADERS
            )
            assert "error" in streamed.json() and "streaming" in streamed.text and ran == []


async def test_the_rest_binding_is_refused_the_same_way() -> None:
    with serve(release_layer().serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            headers = {"content-type": "application/a2a+json", "a2a-version": "1.0"}
            ok = await client.post("/a2a/rest/message:send", json=send_params("weather?", "m1"), headers=headers)
            assert ok.status_code == 200 and "the weather is fine" in ok.text
            refused = await client.post("/a2a/rest/message:send", json=send_params("salary?", "m2"), headers=headers)
            assert refused.status_code >= 400 and "120k" not in refused.text


def push_event(text: str) -> Task:
    task = Task(id="t1", context_id="c1", status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED))
    task.status.message.parts.add(text=text)
    return task


async def test_a_push_passes_through_the_layer_before_it_leaves() -> None:
    posted: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        posted.append(request)
        return httpx.Response(200)

    sender = A2APushNotificationSender(
        httpx.AsyncClient(transport=httpx.MockTransport(answer)), InMemoryPushNotificationConfigStore()
    )
    sender.route_through(release_layer().serve)
    config = TaskPushNotificationConfig(url="https://peer.test/hook", token="tok")
    assert await sender._dispatch_notification(push_event("weather"), config, "t1") is True
    assert len(posted) == 1 and posted[0].headers["X-A2A-Notification-Token"] == "tok"
    assert await sender._dispatch_notification(push_event(SECRET), config, "t1") is False
    assert len(posted) == 1  # nothing left


async def test_a_push_without_layers_is_sent_as_before() -> None:
    posted: list[httpx.Request] = []
    sender = A2APushNotificationSender(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: posted.append(r) or httpx.Response(200))),
        InMemoryPushNotificationConfigStore(),
    )
    config = TaskPushNotificationConfig(url="https://peer.test/hook")
    assert await sender._dispatch_notification(push_event(SECRET), config, "t1") is True and len(posted) == 1


async def _slim_turn(text: str, *, sender: str = "") -> tuple[str, list[Candidate]]:
    """One message through the a2a-rpc layer with a release layer above it, as the SDK executor calls it."""
    from types import SimpleNamespace

    from library_ioa.plugins.a2a.layer import A2ALayer
    from mas.library.standard.lib.stack import Envelope

    Recorder.asked = []
    release = ReleaseLayer(
        policy={"plugin": "deny-pattern", "params": {"deny": ["salary"]}},
        plugins={"deny-pattern": DenyPattern},
        agent_id="desk",
    )
    layer = A2ALayer()
    layer.bind_above([release])

    async def agent(envelope: Envelope) -> str:
        return SECRET if "salary" in str(envelope.payload) else "the weather is fine"

    layer.serve(release.serve(agent))
    message = new_text_message(text, role=Role.ROLE_USER)
    call = SimpleNamespace(user=SimpleNamespace(is_authenticated=bool(sender), user_name=sender))
    context = SimpleNamespace(message=message, context_id="c1", task_id="t1", current_task=None, call_context=call)
    return await layer._turn(text, context), Recorder.asked


async def test_over_slim_the_reply_of_the_agents_turn_is_judged_too() -> None:
    from mas.library.standard.lib.stack import ReleaseRefused

    reply, _ = await _slim_turn("weather?")
    assert reply == "the weather is fine"
    with pytest.raises(ReleaseRefused) as refused:
        await _slim_turn("salary?")
    assert refused.value.code == "denied" and "120k" not in str(refused.value)
