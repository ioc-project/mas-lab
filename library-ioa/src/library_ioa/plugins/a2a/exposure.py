from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from a2a.server.owner_resolver import resolve_user_scope
from a2a.server.tasks import (
    BasePushNotificationSender,
    InMemoryPushNotificationConfigStore,
)
from a2a.types.a2a_pb2 import TaskPushNotificationConfig
from a2a.utils.errors import InvalidAgentResponseError
from a2a.utils.proto_utils import to_stream_response
from google.protobuf.json_format import MessageToDict
from mas.library.standard.lib.comm.receive_host import run_once
from mas.library.standard.lib.stack import Handler, caller_owner, conversation_id
from mas.runtime.boundary.webserver import WebServerContract, WebServerHandle
from mas.runtime.spec.endpoint_usage import usage_listens

from .agentcard import agent_card_from_manifest

logger = logging.getLogger(__name__)


class A2APushNotificationSender(BasePushNotificationSender):
    """HTTP push sender that supports A2A token and authentication fields.

    The token and credentials are the peer's own strings from its push config (protobuf text
    fields), sent back to the peer's URL as given. They are never read as secret references.
    """

    def __init__(self, *args: Any, delivery: DeliveryController | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.delivery = delivery

    async def _dispatch_notification(
        self,
        event: Any,
        push_info: TaskPushNotificationConfig,
        task_id: str,
    ) -> bool:
        payload = to_stream_response(event)
        if self.delivery is not None:
            try:
                payload = await self.delivery.release(
                    payload,
                    kind="push",
                    destination=push_info.url,
                    task_id=task_id,
                )
            except InvalidAgentResponseError:
                return False
        headers: dict[str, str] = {}
        credentials = push_info.authentication.credentials
        token = push_info.token
        if push_info.authentication.scheme and credentials:
            headers["Authorization"] = f"{push_info.authentication.scheme} {credentials}"
        elif token:
            headers["X-A2A-Notification-Token"] = token
        try:
            response = await self._client.post(
                push_info.url,
                json=MessageToDict(payload),
                headers=headers,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.exception("A2A push notification failed for task %s", task_id)
            return False
        return True

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass
class A2AExposureHandle:
    host: str
    port: int
    server: WebServerHandle
    delivery: DeliveryController | None = None

    def close(self) -> None:
        self.server.close()


def _media(value: Any) -> str:
    """A media type without its parameters, lower case (empty when none)."""
    return str(value or "").partition(";")[0].strip().lower()


class A2AExposure:
    """On-demand A2A web exposure for a manifest-backed agent."""

    # Declarations the conformance kit reads: the wires one application serves, and settings the exposure refuses
    # (constructor arguments, ``ValueError`` at construction or when the application is built) or accepts.
    wires = ("jsonrpc", "rest")
    bad_settings = (
        {"agentCard": False},
        {"endpoint": {"protocol": "slim", "usage": "listen", "url": "http://127.0.0.1:9100"}},
        {"endpoint": {"protocol": "a2a", "usage": "connect", "url": "http://127.0.0.1:9100"}},
        {"endpoint": {"protocol": "a2a", "usage": "listen", "url": "agent.example:9100"}},
        {"endpoint": {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:9100/prefix"}},
        {"endpoint": {"protocol": "a2a", "usage": "listen", "url": "https://agent.example"}},
        {
            "endpoint": {
                "protocol": "a2a",
                "usage": "listen",
                "url": "http://127.0.0.1:9100",
                "a2a": {"grpc_port": 9101, "admission": {"callers": {}}},
            }
        },
    )
    good_settings = (
        {},
        {"endpoint": {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:9100"}},
    )

    def __init__(
        self,
        *,
        agentCard: bool = True,
        host: str = "127.0.0.1",
        port: int = 8000,
        grpc_port: int | None = None,
        capabilities: dict[str, Any] | None = None,
        endpoint: dict[str, Any] | None = None,
        webserver: WebServerContract | None = None,
        inbound: Callable[[Handler], Handler] | None = None,
        protocols: dict[str, Callable[[list[str], str, str], str]] | None = None,
    ) -> None:
        self.inbound = inbound
        # media type -> handler(texts, session_id, caller) -> reply text. A message whose parts carry one of these
        # types goes to its handler and never starts an agent turn.
        self.protocols = {_media(name): handler for name, handler in (protocols or {}).items()}
        self.agent_card_enabled = agentCard
        self.host = host
        self.port = port
        self.grpc_port = grpc_port
        self.public_url: str | None = None
        self.admission: Any = None
        self.grpc_url: str | None = None
        self.capabilities = dict(capabilities or {})
        if endpoint is not None:
            self._configure_from_application_endpoint(endpoint)
        if webserver is None:
            from mas.runtime.registry import get_registry

            webserver = get_registry().create(
                "webserver",
                binding={"type": "uvicorn"},
            )
        self._webserver = webserver

    def _configure_from_application_endpoint(self, endpoint: dict[str, Any]) -> None:
        from library_ioa.plugins.a2a.grpc_extra import a2a_plugin_type

        if a2a_plugin_type(str(endpoint.get("protocol") or "")) != "a2a":
            raise ValueError("A2A exposure requires an Application endpoint with protocol: a2a")
        usage = endpoint.get("usage")
        deploys_endpoint = usage_listens(usage) if usage is not None else endpoint.get("expose") is True
        if not deploys_endpoint:
            raise ValueError("A2A Application endpoint must set usage: listen or [connect, listen]")
        public_url = str(endpoint.get("url") or "")
        parsed_url = urlsplit(public_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
            raise ValueError("A2A Application url must be an absolute HTTP(S) URL")
        if parsed_url.path not in {"", "/"}:
            raise ValueError("A2A Application url cannot include a path prefix")

        a2a_config = endpoint.get("a2a") or {}
        self._delivery_binding = a2a_config.get("delivery_policy")
        self.delivery_timeout = float(a2a_config.get("delivery_timeout", self.delivery_timeout))
        if self._delivery_binding is not None and self.delivery_policy is not None:
            raise ValueError("Configure an A2A delivery policy either directly or through the endpoint")
        listen = a2a_config.get("listen") or {}
        if parsed_url.scheme == "https" and not listen:
            raise ValueError("An HTTPS advertised url requires a2a.listen settings for the local HTTP server")
        self.host = str(listen.get("host") or parsed_url.hostname)
        self.port = int(listen.get("port") or parsed_url.port or (443 if parsed_url.scheme == "https" else 80))
        self.public_url = public_url.rstrip("/")
        self.grpc_port = a2a_config.get("grpc_port")
        configured_grpc_url = a2a_config.get("grpc_url")
        self.grpc_url = (
            str(configured_grpc_url)
            if configured_grpc_url
            else f"{parsed_url.hostname}:{self.grpc_port}"
            if self.grpc_port is not None
            else None
        )
        self.capabilities = dict(a2a_config.get("capabilities") or {})
        if "admission" in a2a_config:
            from .server.app import checked_admission

            callers = (a2a_config["admission"] or {}).get("callers")
            self.admission = checked_admission(dict(callers) if isinstance(callers, dict) else {})
            if self.grpc_port is not None:
                raise ValueError("A2A admission is enforced on HTTP only; remove grpc_port or admission")

    def card_for(self, manifest: dict[str, Any]) -> dict[str, Any]:
        """The agent card this exposure serves for ``manifest``, as plain data. Known before it listens."""
        return MessageToDict(self._card(manifest))

    def _card(self, manifest: dict[str, Any]) -> Any:
        url = self.public_url or f"http://{self.host}:{self.port}"
        grpc_url = self.grpc_url or (f"{self.host}:{self.grpc_port}" if self.grpc_port is not None else None)
        return agent_card_from_manifest(
            manifest,
            url=url,
            grpc_url=grpc_url,
            capabilities=self.capabilities,
            media_types=list(self.protocols),
        )

    def build_app(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> Any:
        from .server.app import build_app
        from .server.executor import MasLabAgentExecutor

        if not self.agent_card_enabled:
            raise ValueError("A2A exposure requires agentCard=true")
        push_config_store = None
        push_sender = None
        if self.capabilities.get("pushNotifications"):
            push_config_store = InMemoryPushNotificationConfigStore(owner_resolver=resolve_user_scope)
            push_sender = A2APushNotificationSender(
                httpx.AsyncClient(timeout=10),
                push_config_store,
                delivery=delivery,
            )
        return build_app(
            self._card(manifest),
            MasLabAgentExecutor(self._adapt_runtime_handler(handler, self.protocols)),
            push_config_store=push_config_store,
            push_sender=push_sender,
            admission=self.admission,
            inbound=self.inbound,
        )

    @staticmethod
    def _adapt_runtime_handler(
        handler: Callable[..., Any], protocols: dict[str, Callable[[list[str], str, str], str]] | None = None
    ) -> Callable[..., Any]:
        seen: OrderedDict[Any, Any] = OrderedDict()
        lock = threading.Lock()

        def invoke(
            prompt: str,
            *,
            context: Any = None,
            cancel_event: Any = None,
            notify: Any = None,
            **kwargs: Any,
        ) -> Any:
            message = getattr(context, "message", None)
            metadata = getattr(message, "metadata", None)
            metadata = (
                metadata if isinstance(metadata, dict) else MessageToDict(metadata) if metadata is not None else {}
            )
            upstream_correlation_id: int | None = None
            try:
                value = metadata.get("mas.correlation_id")
                if value not in (None, ""):
                    upstream_correlation_id = int(value)
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid A2A mas.correlation_id metadata")
            runtime_kwargs = dict(kwargs)
            caller_call_id = str(metadata.get("mas.caller_call_id") or "")
            if caller_call_id:
                runtime_kwargs["parent_call_id"] = caller_call_id
            if upstream_correlation_id is not None:
                runtime_kwargs["upstream_correlation_id"] = upstream_correlation_id
            call = getattr(context, "call_context", None)
            user = getattr(call, "user", None)
            if user is not None and user.is_authenticated and user.user_name:
                # the conversation belongs to its caller: the handler never sees the id the caller sent, so two callers
                # that use one id are two conversations. A send that names only a task gets a fresh context id from the
                # SDK; the conversation is the task's own.
                task = context.current_task
                client = str((task.context_id if task is not None else context.context_id) or "")
                session_id = conversation_id(caller_owner(str(user.user_name or "")), client)
            else:
                session_id = str(getattr(context, "context_id", "") or "")
                if session_id.startswith("own."):
                    raise ValueError("a contextId cannot look like a caller's conversation id")
                if not session_id:
                    session_id = str(uuid4())
                    try:
                        context.context_id = session_id
                    except Exception:
                        pass
            caller = str(user.user_name or "") if user is not None and user.is_authenticated else ""
            if caller:
                runtime_kwargs["caller"] = caller
            message_id = str(getattr(message, "message_id", "") or "")

            kinds = {_media(part.media_type) for part in getattr(message, "parts", ())}
            used = kinds & set(protocols or ())
            if used:
                if kinds != used or len(used) != 1:
                    raise ValueError("a message carries one protocol media type or plain parts, not both")
                media = next(iter(used))
                texts = [part.text for part in message.parts]
                reply = protocols[media](texts, session_id, caller)
                return {"text": reply, "media_type": media, "context_id": session_id}

            ran: list[bool] = []

            def run() -> Any:
                ran.append(True)
                told: list[str] = []

                def tell(text: str) -> None:
                    told.append(text)
                    notify(text)

                kwargs_ = {**runtime_kwargs, "notify": tell} if notify is not None else runtime_kwargs
                result = handler(
                    prompt,
                    turn_id=(message_id or getattr(context, "task_id", "") or "u1"),
                    context_id=session_id,
                    **kwargs_,
                )
                return result, told

            # a repeat of a message id from the same caller in the same conversation is the first one's result, and
            # the caller is told again what the first run told its caller while it ran
            result, told = run_once(seen, lock, (session_id, caller, message_id), run) if message_id else run()
            if not ran and notify is not None:
                for text in told:
                    notify(text)
            if isinstance(result, dict) and not result.get("context_id"):
                result = dict(result)
                result["context_id"] = session_id
            return result

        return invoke

    def serve_blocking(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> None:
        app = self.build_app(manifest, handler)
        if self.grpc_port is not None:
            from .server import start_grpc_server

            async def serve_all() -> None:
                grpc_server = await start_grpc_server(
                    app.state.a2a_request_handler,
                    host=self.host,
                    port=self.grpc_port,
                )
                try:
                    serve_async = getattr(self._webserver, "serve_async", None)
                    if not callable(serve_async):
                        raise RuntimeError("The selected webserver plugin does not support shared-loop gRPC serving")
                    await serve_async(app, host=self.host, port=self.port)
                finally:
                    await grpc_server.stop(grace=5)

            asyncio.run(serve_all())
            return
        self._webserver.serve_blocking(
            app,
            host=self.host,
            port=self.port,
        )

    def serve_background(self, manifest: dict[str, Any], handler: Callable[..., Any]) -> A2AExposureHandle:
        if self.grpc_port is not None:
            raise RuntimeError("a2a.grpc_port is served only by mas-ctl serve. chat, tui, and run-mas listen on HTTP.")
        app = self.build_app(manifest, handler)
        server = self._webserver.serve_background(
            app,
            host=self.host,
            port=self.port,
        )
        return A2AExposureHandle(self.host, self.port, server, app.state.a2a_delivery)
