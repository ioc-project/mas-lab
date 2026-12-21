#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What the layers above an A2A server see: every request it answers, and every push it sends, is an exchange.

A tap layer records each exchange (the envelope and the reply) with no policy in it, so these tests hold the contract
the protocol keeps with any layer: the keys on the envelope, the typed reply, and the pass through the chain.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from a2a.helpers import new_text_message
from a2a.server.tasks import InMemoryPushNotificationConfigStore
from a2a.types.a2a_pb2 import Role, Task, TaskPushNotificationConfig, TaskState, TaskStatus
from a2a_serving import HEADERS, rpc, send_params, serve
from library_ioa.plugins.a2a.exposure import A2APushNotificationSender
from library_ioa.plugins.a2a.layer import A2ALayer
from library_ioa.plugins.a2a.server.app import _operation_of
from mas.library.standard.lib.stack import Envelope, Layer, ReleaseRefused
from mas.library.standard.lib.stack.exchange import (
    CANCEL,
    DIRECTION,
    GET,
    IN,
    LIST,
    MANAGE,
    NOTIFY,
    OPERATION,
    OUT,
    TASK,
    Reply,
)


class Tap(Layer):
    """Records each exchange, and applies ``change`` to the reply when it is given one."""

    def __init__(self, change: Any = None) -> None:
        super().__init__()
        self.seen: list[tuple[Envelope, Any]] = []
        self._change = change

    def serve(self, handler: Any) -> Any:
        async def tapped(envelope: Envelope) -> Any:
            if envelope.meta.get(DIRECTION) == OUT:
                self.seen.append((envelope, None))
                return await handler(envelope)
            reply = await handler(envelope)
            self.seen.append((envelope, reply))
            return self._change(reply) if self._change else reply

        return tapped


@pytest.mark.parametrize(
    "http_method, path, body, rest, expected",
    [
        ("POST", "/", {"method": "SendMessage"}, False, (TASK, False)),
        ("POST", "/", {"method": "SendStreamingMessage"}, False, (TASK, True)),
        ("POST", "/", {"method": "GetTask"}, False, (GET, False)),
        ("POST", "/", {"method": "ListTasks"}, False, (LIST, False)),
        ("POST", "/", {"method": "CancelTask"}, False, (CANCEL, False)),
        ("POST", "/", {"method": "SubscribeToTask"}, False, (GET, True)),
        ("POST", "/", {"method": "GetExtendedAgentCard"}, False, (MANAGE, False)),
        ("POST", "/", {"method": "CreateTaskPushNotificationConfig"}, False, (MANAGE, False)),
        ("POST", "/", {"method": "Nope"}, False, (MANAGE, False)),
        ("POST", "/", None, False, (MANAGE, False)),
        ("POST", "/a2a/rest/message:send", {}, True, (TASK, False)),
        ("POST", "/a2a/rest/message:stream", {}, True, (TASK, True)),
        ("GET", "/a2a/rest/tasks/t1", None, True, (GET, False)),
        ("GET", "/a2a/rest/tasks", None, True, (LIST, False)),
        ("POST", "/a2a/rest/tasks/t1:cancel", {}, True, (CANCEL, False)),
        ("GET", "/a2a/rest/tasks/t1:subscribe", None, True, (GET, True)),
        ("GET", "/a2a/rest/tasks/t1/pushNotificationConfigs", None, True, (MANAGE, False)),
        ("GET", "/a2a/rest/extendedAgentCard", None, True, (MANAGE, False)),
    ],
)
def test_a_request_is_named_by_what_it_asks(http_method: str, path: str, body: Any, rest: bool, expected: Any) -> None:
    assert _operation_of(http_method, path, body, rest=rest) == expected


async def test_every_request_the_http_server_answers_is_an_exchange_with_a_typed_reply() -> None:
    tap = Tap()
    with serve(tap.serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            sent = await client.post("/", json=rpc("SendMessage", send_params("weather?", "m1")), headers=HEADERS)
            await client.post("/", json=rpc("ListTasks", {}), headers=HEADERS)
            await client.post("/", json=rpc("CancelTask", {"id": "t9"}), headers=HEADERS)
    assert [(e.meta[OPERATION], e.meta[DIRECTION], e.meta["stream"]) for e, _ in tap.seen] == [
        (TASK, IN, False),
        (LIST, IN, False),
        (CANCEL, IN, False),
    ]
    first, reply = tap.seen[0]
    assert first.meta["context_id"] or first.meta["message_id"] == "m1"
    assert isinstance(reply, Reply) and b"the weather is fine" in reply.payload
    assert sent.status_code == 200 and "the weather is fine" in sent.text


async def test_a_layer_that_changes_the_reply_changes_what_the_caller_gets() -> None:
    tap = Tap(change=lambda reply: reply.with_payload(reply.payload.replace(b"weather", b"climate")))
    with serve(tap.serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            sent = await client.post("/", json=rpc("SendMessage", send_params("weather?", "m1")), headers=HEADERS)
    assert sent.status_code == 200 and "the climate is fine" in sent.text
    assert int(sent.headers["content-length"]) == len(sent.content)


async def test_a_stream_is_marked_so_a_layer_does_not_wait_for_one_answer() -> None:
    tap = Tap()
    with serve(tap.serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            await client.post("/", json=rpc("SendStreamingMessage", send_params("weather?", "m1")), headers=HEADERS)
    assert tap.seen and tap.seen[0][0].meta["stream"] is True and not isinstance(tap.seen[0][1], Reply)


async def test_a_refusal_raised_by_a_layer_is_an_a2a_error_with_its_code_and_nothing_else() -> None:
    class Refuse(Layer):
        def serve(self, handler: Any) -> Any:
            async def refuse(envelope: Envelope) -> Any:
                raise ReleaseRefused("because")

            return refuse

    with serve(Refuse().serve) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            rpc_refused = await client.post("/", json=rpc("SendMessage", send_params("x", "m1")), headers=HEADERS)
            headers = {"content-type": "application/a2a+json", "a2a-version": "1.0"}
            rest_refused = await client.post("/a2a/rest/message:send", json=send_params("x", "m2"), headers=headers)
    assert "error" in rpc_refused.json() and "because" in rpc_refused.text
    assert rest_refused.status_code >= 400 and "because" in rest_refused.text


def push_event() -> Task:
    task = Task(id="t1", context_id="c1", status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED))
    task.status.message.parts.add(text="done")
    return task


def sender(posted: list[httpx.Request]) -> A2APushNotificationSender:
    def answer(request: httpx.Request) -> httpx.Response:
        posted.append(request)
        return httpx.Response(200)

    return A2APushNotificationSender(
        httpx.AsyncClient(transport=httpx.MockTransport(answer)), InMemoryPushNotificationConfigStore()
    )


async def test_a_push_is_an_exchange_going_out_and_is_posted_after_the_layers() -> None:
    posted: list[httpx.Request] = []
    tap = Tap()
    push = sender(posted)
    push.route_through(tap.serve)
    config = TaskPushNotificationConfig(url="https://peer.test/hook", token="tok")
    assert await push._dispatch_notification(push_event(), config, "t1") is True
    ((envelope, reply),) = tap.seen
    assert (envelope.meta[OPERATION], envelope.meta[DIRECTION], envelope.meta["destination"]) == (
        NOTIFY,
        OUT,
        "https://peer.test/hook",
    )
    assert envelope.meta["task_id"] == "t1" and b"done" in envelope.payload and reply is None
    assert len(posted) == 1 and posted[0].headers["X-A2A-Notification-Token"] == "tok"


async def test_a_push_a_layer_refuses_is_not_posted() -> None:
    class Refuse(Layer):
        def serve(self, handler: Any) -> Any:
            async def refuse(envelope: Envelope) -> Any:
                raise ReleaseRefused("no")

            return refuse

    posted: list[httpx.Request] = []
    push = sender(posted)
    push.route_through(Refuse().serve)
    assert (
        await push._dispatch_notification(push_event(), TaskPushNotificationConfig(url="https://p.test/"), "t1")
        is False
    )
    assert posted == []


async def test_a_push_with_no_layers_is_posted_as_before() -> None:
    posted: list[httpx.Request] = []
    config = TaskPushNotificationConfig(url="https://peer.test/hook")
    assert await sender(posted)._dispatch_notification(push_event(), config, "t1") is True and len(posted) == 1


async def test_a_push_the_peer_does_not_answer_is_reported_not_raised() -> None:
    push = A2APushNotificationSender(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))),
        InMemoryPushNotificationConfigStore(),
    )
    config = TaskPushNotificationConfig(url="https://peer.test/hook")
    assert await push._dispatch_notification(push_event(), config, "t1") is False


async def test_over_slim_the_layers_above_see_the_agents_turn_as_an_exchange_coming_in() -> None:
    tap = Tap()
    layer = A2ALayer()
    layer.bind_above([tap])

    async def agent(envelope: Envelope) -> str:
        return "the weather is fine"

    layer.serve(tap.serve(agent))
    call = SimpleNamespace(user=SimpleNamespace(is_authenticated=True, user_name="alice"))
    message = new_text_message("weather?", role=Role.ROLE_USER)
    context = SimpleNamespace(message=message, context_id="c1", task_id="t1", current_task=None, call_context=call)
    assert await layer._turn("weather?", context) == "the weather is fine"
    ((envelope, reply),) = tap.seen
    assert (envelope.meta[OPERATION], envelope.meta[DIRECTION], envelope.meta["sender"]) == (TASK, IN, "alice")
    assert reply == "the weather is fine"
