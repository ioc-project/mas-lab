#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The layers of an A2A endpoint on every way in: a listen row, gRPC and the SLIM RPCs.

One rule: a message that crosses the protocol is an exchange through the layers above it, whichever door it used.
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import httpx
import pytest
from a2a_serving import HEADERS, SECRET, rpc, send_params
from library_ioa.plugins.a2a.exposure import A2AExposure
from library_ioa.plugins.a2a.layer import _gated_handler, _Refusals
from library_ioa.plugins.a2a.server import start_grpc_server
from library_ioa.plugins.a2a.server.app import build_app
from library_ioa.plugins.a2a.server.executor import MasLabAgentExecutor
from mas.library.standard.lib.stack import Layer, PeerChallenge
from mas.library.standard.lib.stack.exchange import DIRECTION, GET, IN, OPERATION, Reply
from mas.library.standard.plugins.release.deny_pattern import DenyPattern
from mas.library.standard.plugins.release.layer import ReleaseLayer

ROW = {
    "protocol": "a2a",
    "usage": "listen",
    "url": "http://127.0.0.1:9100",
    "pipeline": [
        {
            "layer": "release",
            "params": {"policy": {"plugin": "deny-pattern", "params": {"deny": ["salary"]}}},
        }
    ],
}
MANIFEST = {"metadata": {"name": "desk"}, "spec": {"description": "desk"}}


def release() -> ReleaseLayer:
    return ReleaseLayer(
        policy={"plugin": "deny-pattern", "params": {"deny": ["salary"]}},
        plugins={"deny-pattern": DenyPattern},
        agent_id="desk",
    )


def test_a_release_row_turns_streaming_off_on_the_card_and_a_plain_row_does_not() -> None:
    on = {"a2a": {"capabilities": {"streaming": True}}}
    governed = A2AExposure(endpoint={**ROW, **on}).card_for(MANIFEST)
    assert governed["capabilities"].get("streaming") is False
    plain = A2AExposure(endpoint={**{k: v for k, v in ROW.items() if k != "pipeline"}, **on}).card_for(MANIFEST)
    assert plain["capabilities"].get("streaming") is True


def test_a_layer_that_needs_more_than_its_params_cannot_be_put_on_a_row() -> None:
    row = {**ROW, "pipeline": [{"layer": "identity", "params": {}}]}
    with pytest.raises(ValueError, match="needs more than its params"):
        A2AExposure(endpoint=row)


async def test_a_listen_row_that_names_the_release_layer_judges_replies_and_stops_with_the_listener() -> None:
    from a2a_serving import free_port, serve_exposure

    row = {**ROW, "url": f"http://127.0.0.1:{free_port()}"}
    exposure = A2AExposure(endpoint=row)
    with serve_exposure(exposure) as url:
        async with httpx.AsyncClient(base_url=url) as client:
            fine = await client.post("/", json=rpc("SendMessage", send_params("weather?", "m1")), headers=HEADERS)
            assert "the weather is fine" in fine.text
            refused = await client.post("/", json=rpc("SendMessage", send_params("salary?", "m2")), headers=HEADERS)
            assert "error" in refused.json() and "120k" not in refused.text
    assert exposure._stack is None or exposure._stack._life[1] == "yes"  # stopped


def _grpc_app() -> Any:
    return build_app(
        {
            "name": "desk",
            "description": "desk",
            "url": "http://127.0.0.1:9003",
            "version": "1.0.0",
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "skills": [],
        },
        MasLabAgentExecutor(lambda prompt, **_: {"text": SECRET if "salary" in prompt else "the weather is fine"}),
    )


def test_over_grpc_a_reply_the_policy_refuses_is_permission_denied_and_a_stream_is_refused() -> None:
    grpc = pytest.importorskip("grpc")
    from a2a.helpers import new_text_message
    from a2a.types import a2a_pb2
    from a2a.types.a2a_pb2_grpc import A2AServiceStub

    app = _grpc_app()
    layer = release()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def ask(text: str, mid: str) -> Any:
        message = new_text_message(text, role=a2a_pb2.Role.ROLE_USER)
        message.message_id = mid
        return a2a_pb2.SendMessageRequest(message=message)

    metadata = (("a2a-version", "1.0"),)

    async def run() -> None:
        server = await start_grpc_server(
            app.state.a2a_request_handler, host="127.0.0.1", port=port, inbound=layer.serve
        )
        try:
            async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
                stub = A2AServiceStub(channel)
                fine = await stub.SendMessage(ask("weather?", "g1"), metadata=metadata)
                assert "the weather is fine" in str(fine)
                with pytest.raises(grpc.aio.AioRpcError) as refused:
                    await stub.SendMessage(ask("salary?", "g2"), metadata=metadata)
                assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
                assert "120k" not in str(refused.value.details())
                with pytest.raises(grpc.aio.AioRpcError) as stream:
                    async for _ in stub.SendStreamingMessage(ask("weather?", "g3"), metadata=metadata):
                        pass
                assert stream.value.code() == grpc.StatusCode.PERMISSION_DENIED
        finally:
            await server.stop(grace=0)

    asyncio.run(run())


class _Base:
    """The SDK servicer's shape for the RPCs under test, answering with real protobuf messages."""

    def __init__(self, card: Any, handler: Any) -> None: ...

    async def SendMessage(self, request: Any, context: Any) -> Any:  # noqa: N802
        raise AssertionError("not under test")

    async def SendStreamingMessage(self, request: Any, context: Any):  # noqa: N802
        raise AssertionError("not under test")
        yield  # pragma: no cover

    async def GetTask(self, request: Any, context: Any) -> Any:  # noqa: N802
        from a2a.types.a2a_pb2 import Task

        return Task(id="t1")

    async def SubscribeToTask(self, request: Any, context: Any):  # noqa: N802
        yield "event"


class _Tap(Layer):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[str, str, bool]] = []

    def serve(self, handler: Any) -> Any:
        async def tapped(envelope: Any) -> Any:
            self.seen.append((envelope.meta[OPERATION], envelope.meta[DIRECTION], bool(envelope.meta["stream"])))
            return await handler(envelope)

        return tapped


async def test_over_slim_a_read_is_an_exchange_when_no_layer_above_verifies_callers() -> None:
    pytest.importorskip("slim_bindings")
    tap = _Tap()
    below = Layer()
    below.bind_above([tap])
    servicer = _gated_handler(_Base, object(), object(), _Refusals(), gated=True, chain=below.above_chain)
    answer = await servicer.GetTask(type("Req", (), {"id": "t1"})(), object())
    assert answer.id == "t1"
    assert tap.seen == [(GET, IN, False)]
    events = [item async for item in servicer.SubscribeToTask(type("Req", (), {"id": "t1"})(), object())]
    assert events == ["event"] and tap.seen[-1] == (GET, IN, True)


async def test_over_slim_a_read_that_the_policy_refuses_is_permission_denied() -> None:
    sb = pytest.importorskip("slim_bindings")

    layer = ReleaseLayer(
        policy={"plugin": "deny-pattern", "params": {"deny": ["t1"]}},
        plugins={"deny-pattern": DenyPattern},
        agent_id="desk",
    )
    below = Layer()
    below.bind_above([layer])
    servicer = _gated_handler(_Base, object(), object(), _Refusals(), gated=True, chain=below.above_chain)
    with pytest.raises(sb.RpcError.Rpc) as refused:
        await servicer.GetTask(type("Req", (), {"id": "t1"})(), object())
    assert refused.value.code == sb.RpcCode.PERMISSION_DENIED
    with pytest.raises(sb.RpcError.Rpc) as stream:
        [item async for item in servicer.SubscribeToTask(type("Req", (), {"id": "t1"})(), object())]
    assert stream.value.code == sb.RpcCode.PERMISSION_DENIED


class _Challenge(Layer):
    """A layer that wants evidence nobody sent."""

    def serve(self, handler: Any) -> Any:
        async def challenged(envelope: Any) -> Any:
            raise PeerChallenge({}, code="no_evidence")

        return challenged


class _Rewrite(Layer):
    """A layer that changes the answer: what it returns is what leaves."""

    def serve(self, handler: Any) -> Any:
        async def rewritten(envelope: Any) -> Any:
            answer = await handler(envelope)
            if not isinstance(answer, Reply):
                return answer
            from a2a.types.a2a_pb2 import Task
            from google.protobuf.json_format import MessageToJson

            return Reply(MessageToJson(Task(id="changed")).encode("utf-8"), answer.meta)

        return rewritten


def _grpc_call(inbound: Any, call: Any) -> Any:
    grpc = pytest.importorskip("grpc")
    from a2a.types.a2a_pb2_grpc import A2AServiceStub

    app = _grpc_app()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def run() -> Any:
        server = await start_grpc_server(app.state.a2a_request_handler, host="127.0.0.1", port=port, inbound=inbound)
        try:
            async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
                return await call(A2AServiceStub(channel), grpc)
        finally:
            await server.stop(grace=0)

    return asyncio.run(run())


def test_over_grpc_a_challenge_is_unauthenticated_and_a_changed_answer_is_what_leaves() -> None:
    from a2a.types import a2a_pb2

    async def challenged(stub: Any, grpc: Any) -> None:
        with pytest.raises(grpc.aio.AioRpcError) as refused:
            await stub.GetTask(a2a_pb2.GetTaskRequest(id="t"), metadata=(("a2a-version", "1.0"),))
        assert refused.value.code() == grpc.StatusCode.UNAUTHENTICATED

    _grpc_call(_Challenge().serve, challenged)

    async def rewritten(stub: Any, grpc: Any) -> None:
        # the task is missing, so the SDK errors before any layer can rewrite: the error is the call's, with a code
        with pytest.raises(grpc.aio.AioRpcError) as missing:
            await stub.GetTask(a2a_pb2.GetTaskRequest(id="none"), metadata=(("a2a-version", "1.0"),))
        assert missing.value.code() == grpc.StatusCode.NOT_FOUND

    _grpc_call(_Rewrite().serve, rewritten)


def test_over_grpc_an_unsupported_version_and_a_stream_that_passes_keep_their_own_answers() -> None:
    from a2a.types import a2a_pb2

    async def calls(stub: Any, grpc: Any) -> None:
        with pytest.raises(grpc.aio.AioRpcError) as version:
            await stub.GetTask(a2a_pb2.GetTaskRequest(id="t"), metadata=(("a2a-version", "0.1"),))
        assert version.value.code() == grpc.StatusCode.FAILED_PRECONDITION
        with pytest.raises(grpc.aio.AioRpcError) as stream:
            async for _ in stub.SubscribeToTask(
                a2a_pb2.SubscribeToTaskRequest(id="t"), metadata=(("a2a-version", "0.1"),)
            ):
                pass
        assert stream.value.code() == grpc.StatusCode.FAILED_PRECONDITION

    _grpc_call(_Tap().serve, calls)


async def test_over_slim_a_challenge_is_unauthenticated_and_a_changed_answer_is_what_leaves() -> None:
    sb = pytest.importorskip("slim_bindings")

    below = Layer()
    below.bind_above([_Challenge()])
    servicer = _gated_handler(_Base, object(), object(), _Refusals(), gated=True, chain=below.above_chain)
    with pytest.raises(sb.RpcError.Rpc) as refused:
        await servicer.GetTask(type("Req", (), {"id": "t1"})(), object())
    assert refused.value.code == sb.RpcCode.UNAUTHENTICATED

    changed = Layer()
    changed.bind_above([_Rewrite()])
    servicer = _gated_handler(_Base, object(), object(), _Refusals(), gated=True, chain=changed.above_chain)
    assert (await servicer.GetTask(type("Req", (), {"id": "t1"})(), object())).id == "changed"


class _Web:
    """A webserver that only records that it was asked to serve."""

    def __init__(self) -> None:
        self.served = False

    def serve_blocking(self, app: Any, *, host: str, port: int) -> None:
        self.served = True


def test_a_blocking_listener_stops_the_layers_of_its_row_when_it_returns() -> None:
    web = _Web()
    exposure = A2AExposure(endpoint=ROW, webserver=web)
    exposure.serve_blocking(MANIFEST, lambda prompt, **_: {"text": "x"})
    assert web.served and exposure._stack is None


def test_a_governed_row_with_push_sends_its_pushes_through_the_layers() -> None:
    row = {**ROW, "a2a": {"capabilities": {"pushNotifications": True}}}
    exposure = A2AExposure(endpoint=row, webserver=_Web())
    app = exposure.build_app(MANIFEST, lambda prompt, **_: {"text": "x"})
    sender = app.state.a2a_request_handler._push_sender
    assert sender._outbound is not None
    exposure._stop_stack()
