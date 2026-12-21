#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from google.protobuf.json_format import MessageToJson, Parse
from mas.library.standard.lib.stack import Envelope, Handler, PeerChallenge, ReleaseRefused
from mas.library.standard.lib.stack.exchange import CANCEL, DIRECTION, GET, IN, LIST, MANAGE, OPERATION, TASK, Reply

from library_ioa.plugins.a2a.carrier import A2A_CARRIER

from .app import build_app
from .executor import MasLabAgentExecutor

_GRPC_OPERATIONS = {
    "SendMessageRequest": TASK,
    "GetTaskRequest": GET,
    "ListTasksRequest": LIST,
    "CancelTaskRequest": CANCEL,
    "SubscribeToTaskRequest": GET,
}


def _grpc_envelope(request: Any, context: Any, *, stream: bool) -> Envelope:
    """The exchange one gRPC call is, as the HTTP server builds it: ids from the request, headers from the caller."""
    kind = type(request).__name__
    message = getattr(request, "message", None) if kind == "SendMessageRequest" else None
    text = "".join(part.text for part in message.parts if part.WhichOneof("content") == "text") if message else ""
    headers = {
        str(key).lower(): value.decode("utf-8") if isinstance(value, bytes) else str(value)
        for key, value in (context.invocation_metadata() or ())
    }
    return Envelope(
        payload=text,
        headers=headers,
        meta={
            OPERATION: _GRPC_OPERATIONS.get(kind, MANAGE),
            DIRECTION: IN,
            "stream": stream,
            "carrier": A2A_CARRIER,
            "context_id": str(getattr(message, "context_id", "") or getattr(request, "context_id", "") or ""),
            "message_id": str(getattr(message, "message_id", "") or ""),
            "task_id": str(getattr(message, "task_id", "") or getattr(request, "id", "") or ""),
            "metadata": {},
        },
    )


async def start_grpc_server(
    request_handler: Any, *, host: str, port: int, inbound: Callable[[Handler], Handler] | None = None
) -> Any:
    """Start an SDK gRPC service around an existing A2A request handler.

    With ``inbound`` (the layers' chain) every call is an exchange through it, as on HTTP: the layers see the request
    before the SDK does and the reply before the caller does.
    """
    from library_ioa.plugins.a2a.grpc_extra import load_a2a_grpc

    grpc = load_a2a_grpc()
    try:
        from a2a.server.request_handlers.grpc_handler import GrpcHandler
        from a2a.types.a2a_pb2_grpc import add_A2AServiceServicer_to_server
        from a2a.utils.constants import VERSION_HEADER
        from a2a.utils.errors import (
            A2A_ERROR_MAPPING,
            A2A_ERROR_REASONS,
            A2AError,
            PushNotificationNotSupportedError,
            UnsupportedOperationError,
            VersionNotSupportedError,
        )
        from a2a.utils.grpc_status import status_to_grpc
        from google.protobuf import any_pb2
        from google.rpc import error_details_pb2, status_pb2
        from packaging.version import InvalidVersion, Version
    except ImportError as exc:
        from library_ioa.plugins.a2a.grpc_extra import A2AGrpcExtraError

        raise A2AGrpcExtraError("the A2A gRPC transport") from exc

    class _A2AGrpcHandler(GrpcHandler):
        async def _through_layers(self, request: Any, context: Any, run: Any, *, stream: bool) -> Any:
            """Run ``run`` as the last step of the layers' chain; a refusal is the call's error, never a reply."""

            async def proceed(envelope: Envelope) -> Any:
                result = await run() if not stream else run()
                if stream:
                    return result  # a stream has no single answer for a layer to judge
                return Reply(MessageToJson(result).encode("utf-8"), {"result": result})

            envelope = _grpc_envelope(request, context, stream=stream)
            try:
                reply = await inbound(proceed)(envelope)
            except PeerChallenge as refused:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, f"refused:{refused.code or 'unauthenticated'}")
            except ReleaseRefused as refused:
                await context.abort(grpc.StatusCode.PERMISSION_DENIED, f"refused:{refused.code}")
            if stream or not isinstance(reply, Reply):
                return reply
            kept = reply.meta["result"]
            if reply.payload == MessageToJson(kept).encode("utf-8"):
                return kept
            return Parse(reply.payload, type(kept)())  # a layer changed the answer: that is what leaves

        async def _handle_unary(self, request: Any, context: Any, handler_func: Any, default_response: Any) -> Any:
            if inbound is None:
                return await super()._handle_unary(request, context, handler_func, default_response)
            failed: list[Any] = []

            async def run() -> Any:
                server_context = self._build_call_context(context, request)
                return await handler_func(server_context)

            try:
                return await self._through_layers(request, context, run, stream=False)
            except A2AError as error:
                failed.append(error)
            await self.abort_context(failed[0], context)
            return default_response

        async def _handle_stream(self, request: Any, context: Any, handler_func: Any) -> Any:
            if inbound is None:
                async for item in super()._handle_stream(request, context, handler_func):
                    yield item
                return

            def run() -> Any:
                return handler_func(self._build_call_context(context, request))

            try:
                async for item in await self._through_layers(request, context, run, stream=True):
                    yield item
            except A2AError as error:
                await self.abort_context(error, context)

        def _build_call_context(self, context: Any, request: Any) -> Any:
            server_context = super()._build_call_context(context, request)
            metadata = context.invocation_metadata() or ()
            headers = {
                str(key).lower(): value.decode("utf-8") if isinstance(value, bytes) else str(value)
                for key, value in metadata
            }
            from library_ioa.plugins.a2a.server.app import without_credential_headers

            server_context.state["headers"] = without_credential_headers(headers)
            actual_version = headers.get(VERSION_HEADER.lower()) or "0.3"
            try:
                supported = Version(actual_version).major == Version("1.0").major
            except InvalidVersion:
                supported = False
            if not supported:
                raise VersionNotSupportedError(
                    message=(
                        f"A2A version '{actual_version}' is not supported by this handler. Expected version '1.0'."
                    )
                )
            return server_context

        async def abort_context(self, error: Any, context: Any) -> None:
            unimplemented_errors = (
                PushNotificationNotSupportedError,
                UnsupportedOperationError,
                VersionNotSupportedError,
            )
            if not isinstance(error, unimplemented_errors):
                await super().abort_context(error, context)
                return

            mapping = A2A_ERROR_MAPPING[type(error)]
            error_info = error_details_pb2.ErrorInfo(
                reason=mapping.reason or A2A_ERROR_REASONS.get(type(error), "UNKNOWN_ERROR"),
                domain="a2a-protocol.org",
            )
            grpc_code = getattr(grpc.StatusCode, mapping.grpc_status, grpc.StatusCode.UNKNOWN)
            status = status_pb2.Status(
                code=grpc_code.value[0],
                message=getattr(error, "message", str(error)),
            )
            detail = any_pb2.Any()
            detail.Pack(error_info)
            status.details.append(detail)
            rich_status = status_to_grpc(status)
            trailing = list(context.trailing_metadata() or ())
            trailing.extend(rich_status.trailing_metadata)
            context.set_trailing_metadata(tuple(trailing))
            await context.abort(rich_status.code, rich_status.details)

    server = grpc.aio.server()
    add_A2AServiceServicer_to_server(_A2AGrpcHandler(request_handler), server)
    bound_port = server.add_insecure_port(f"{host}:{port}")
    if not bound_port:
        raise OSError(f"Could not bind A2A gRPC server to {host}:{port}")
    await server.start()
    return server


__all__ = ["MasLabAgentExecutor", "build_app", "start_grpc_server"]
