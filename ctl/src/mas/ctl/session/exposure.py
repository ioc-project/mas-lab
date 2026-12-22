#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared A2A (agent_expose) listeners for every live-agent entry point.

``mas-ctl serve``, ``chat``, ``tui``, and ``run-mas`` host ``RuntimeInstance``
objects. When infra marks those hosted agents ``usage: listen`` or
``[connect, listen]``, this module binds the advertised URL through the
``agent_expose`` plugin.

Dedicated ``serve`` is blocking (the process *is* the server). Chat / TUI /
run-mas keep stdin or curses as the conversation and bind in the background
for interrogation. ``usage: connect`` peers stay client routes; another process
owns those listen ports.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator

from mas.ctl.infra.resolve import application_endpoint_is_deployed
from mas.ctl.manifest.mas_agent_merge import has_standalone_send_api
from mas.ctl.session.inbox import LoopInbox
from mas.ctl.session.loop import KernelLoop, handler_result
from mas.ctl.session.user_mailbox import UserMailbox
from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
from mas.runtime.aio import new_thread
from mas.runtime.boundary.delegation.policy import reachable_peers
from mas.runtime.boundary.loop import AgentLoop
from mas.runtime.engine.leaf import leaf_engine

if TYPE_CHECKING:
    from mas.ctl.hooks.runner import LifecycleSession

logger = logging.getLogger(__name__)

_WILDCARD_HOSTS = {"0.0.0.0", "::", "[::]"}


class _SilentDisplay:
    def on_user(self, text: str, *, turn_id: str = "") -> None:
        return None

    def on_agent(self, text: str) -> None:
        return None

    def on_turn_error(self, message: str, *, detail: str = "") -> None:
        return None

    def on_hitl_request(self, request: Any) -> None:
        return None

    def on_system(self, message: str) -> None:
        return None

    def on_error(self, message: str) -> None:
        return None


MAX_CONVERSATIONS = 1024


def _answers_by_name(manifest: Mapping[str, Any]) -> bool:
    """True when the agent lists the ``reply`` send API, which answers a caller by its name."""
    from mas.runtime.boundary.send_api import parse_send_api

    return any(kind == "reply" for kind, _ in parse_send_api(manifest.get("spec")))


class TooManyConversations(RuntimeError):
    """A new ``contextId`` cannot be opened: the limit is reached, or the agent cannot be rebuilt."""


def make_runtime_handler(
    instance: Any,
    *,
    manifest: dict[str, Any] | None = None,
    control_dir: Path | None = None,
    max_conversations: int = MAX_CONVERSATIONS,
    conversation_factory: Callable[[], Any] | None = None,
    infra: Any | None = None,
) -> Any:
    """Queue A2A ``message/send`` onto one runtime per conversation.

    ``context_id`` is the A2A ``contextId``: pass it to continue that conversation,
    omit it to start a new one. ``caller`` is the verified caller, when the listener verifies one:
    the listener has already put ``context_id`` behind that caller (``conversation_id``).
    The controller also binds this id for outgoing sends, so a peer can
    continue a delegation without mixing callers from different conversations.
    Every conversation runs on its own runtime
    (kernel, context, engine), built by ``conversation_factory`` or, by
    default, ``instance.conversation_factory``. The template ``instance`` is
    never used for a conversation, so conversations never wait on each other
    or see each other's state, whether they run on one thread or several.

    An agent that cannot be rebuilt (no factory) serves the one conversation
    it was given, ``instance`` itself, and refuses a second ``contextId``.
    At most ``max_conversations`` stay open; a further new ``contextId``
    raises :class:`TooManyConversations` instead of growing without bound.
    """
    from mas.ctl.adapters.checkpoint import InMemoryCheckpointStore
    from mas.ctl.session.control_host import ControlDirectoryHost
    from mas.ctl.session.controller import SessionController
    from mas.ctl.session.manager import SessionManager
    from mas.runtime.boundary.control.contract import ControlCapability

    manager = SessionManager(checkpoint_store=InMemoryCheckpointStore(), infra=infra)
    mailbox = SessionTurnMailbox(queue=manager.turn_queue)
    user_mailbox = UserMailbox(limit=1000)
    host: ControlDirectoryHost | None = None
    exchange_hub = None
    if control_dir is not None:
        from mas.runtime.boundary.obs.exchange_hub import ExchangeHub

        exchange_hub = ExchangeHub()
        host = ControlDirectoryHost(
            manager.control(capability=ControlCapability(actor="admin", surface="admin")),
            control_dir,
            hub=exchange_hub,
        )

    factory = conversation_factory or getattr(instance, "conversation_factory", None)
    open_lock = threading.Lock()
    opened: list[Any] = []

    def _instance_for_session() -> Any:
        if factory is None:
            if opened:
                raise TooManyConversations(
                    "this agent was started without a way to rebuild it, so it serves one conversation"
                )
            return instance
        return factory()

    def ensure_session(session_id: str) -> Any:
        with open_lock:
            return _ensure_session_locked(session_id)

    def _ensure_session_locked(session_id: str) -> Any:
        if session_id not in manager.sessions:
            if len(manager.sessions) >= max_conversations:
                raise TooManyConversations(
                    f"{max_conversations} conversations are open; reuse a contextId or restart the listener"
                )
            live = _instance_for_session()
            if manifest and has_standalone_send_api(manifest):  # ``reply`` lands in the user mailbox
                delegation = leaf_engine(live.driver.engine).delegation
                if delegation is not None:
                    delegation.answers = user_mailbox.say
            opened.append(live)
            controller = SessionController(
                instance=live,
                display=_SilentDisplay(),
                exchange_hub=exchange_hub,
                session_id=session_id,
                context_id=session_id,
            )
            manager.create(live, controller, manifest or {}, session_id=session_id)
            if host is not None:
                host.advertise(session_id)
        return manager.get(session_id)

    name = str(((manifest or {}).get("metadata") or {}).get("name") or "agent")
    inbox = LoopInbox(name, KernelLoop(ensure_session=ensure_session), mailbox)

    def handle(
        prompt: str,
        *,
        turn_id: str | None = None,
        context_id: str | None = None,
        parent_call_id: str | None = None,
        upstream_correlation_id: int | None = None,
        caller: str = "",
        notify: Callable[[str], None] | None = None,
        **_: Any,
    ) -> Any:
        if caller and manifest and caller in reachable_peers(manifest) and _answers_by_name(manifest):
            # ``reply`` tells a caller from a peer by its name, so one named like a peer would be answered as that peer
            raise PermissionError(f"the caller {caller!r} is named like a peer of this agent")
        context_id = mailbox.resolve_session_id(context_id)
        # what the agent says to this caller with ``reply`` goes out while the turn runs
        listening = user_mailbox.listen(f"user:{caller}" if caller else "user", notify) if notify else nullcontext()
        with listening:
            reply = inbox.put(
                prompt,
                key=context_id,
                caller=caller,
                turn_id=turn_id or "",
                parent_call_id=parent_call_id or "",
                upstream=upstream_correlation_id,
            )
        result = handler_result(reply)
        if isinstance(result, dict):
            result["context_id"] = context_id
        return result

    def close_conversations() -> None:
        """End the conversations this handler opened (not the template instance)."""
        inbox.close()
        for live in opened:
            if live is instance:
                continue
            plugin_set = getattr(live, "obs_plugin_set", None)
            for closer in (getattr(plugin_set, "close", None), getattr(live, "conversation_close", None)):
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        logger.exception("failed to close a conversation")

    handle.host = host
    handle.inbox = inbox.host
    handle.manager = manager
    handle.close_conversations = close_conversations
    return handle


def make_loop_handler(loop: AgentLoop, agent: str = "agent") -> Any:
    """An ``agent_expose`` handler that hands each A2A ``message/send`` to ``loop``.

    A task the loop's governance refuses, or that the loop cannot complete, is an exception, which
    the exposure answers as a failed task. The loop is closed with ``close_conversations``. Each task is a message
    put to the agent's inbox (``agent`` names it), as for a runtime handler.
    """
    inbox = LoopInbox(agent, loop)

    def handle(
        prompt: str,
        *,
        turn_id: str | None = None,
        context_id: str | None = None,
        parent_call_id: str | None = None,
        upstream_correlation_id: int | None = None,
        caller: str = "",
        headers: Mapping[str, str] | None = None,
        **_: Any,
    ) -> Any:
        reply = inbox.put(
            prompt,
            key=context_id or str(uuid.uuid4()),
            caller=caller,
            turn_id=turn_id or "",
            parent_call_id=parent_call_id or "",
            upstream=upstream_correlation_id,
            headers=headers,
        )
        return handler_result(reply)

    def close_conversations() -> None:
        inbox.close()
        loop.close()

    handle.host = None
    handle.close_conversations = close_conversations
    return handle


def exposure_targets(
    hosted_ids: Iterable[str],
    applications: dict[str, dict[str, Any]],
    *,
    hosted_agent_ids: Iterable[str],
) -> list[str]:
    """Hosted agents this process should bind.

    Every hosted A2A endpoint with ``usage: listen`` or ``[connect, listen]``
    is bound here. ``usage: connect`` stays a client route so a remote
    ``mas-ctl serve`` (or ``--listen``) keeps that listen port.
    """
    owned = [str(item) for item in hosted_agent_ids if str(item).strip()]
    hosted = [str(agent_id) for agent_id in hosted_ids]
    ordered = [agent_id for agent_id in owned if agent_id in hosted]
    ordered.extend(agent_id for agent_id in hosted if agent_id not in ordered)
    return [agent_id for agent_id in ordered if _should_expose(applications.get(agent_id))]


def _should_expose(endpoint: dict[str, Any] | None) -> bool:
    if not isinstance(endpoint, dict):
        return False
    protocol = str(endpoint.get("protocol") or "").strip()
    if protocol != "a2a":
        return False
    return application_endpoint_is_deployed(endpoint)


def start_hosted_exposures(
    instances: dict[str, Any],
    applications: dict[str, dict[str, Any]],
    *,
    hosted_agent_ids: Iterable[str],
    manifests: dict[str, dict[str, Any]] | None = None,
    conversation_factories: dict[str, Callable[[], Any]] | None = None,
    infra: Any | None = None,
    lifecycle: LifecycleSession | None = None,
) -> list[Any]:
    """Bind background listeners for hosted deploy targets. Close the handles.

    ``conversation_factories`` maps an agent id to the function that builds a
    new conversation for it. Without one, the agent's own
    ``instance.conversation_factory`` is used.

    With a ``lifecycle`` session each listener fires ``agent.opened`` once it listens, and
    ``agent.closed`` when its handle is closed.
    """
    provided = dict(manifests or {})
    handles: list[Any] = []
    for agent_id in exposure_targets(
        instances,
        applications,
        hosted_agent_ids=hosted_agent_ids,
    ):
        instance = instances[agent_id]
        endpoint = applications[agent_id]
        manifest = provided.get(agent_id)
        if not isinstance(manifest, dict):
            manifest = {"metadata": {"name": agent_id}, "spec": {}}
        try:
            handles.append(
                expose_agent(
                    instance,
                    manifest,
                    endpoint,
                    blocking=False,
                    conversation_factory=(conversation_factories or {}).get(agent_id),
                    infra=infra,
                    lifecycle=lifecycle,
                    agent_id=agent_id,
                )
            )
        except Exception:
            close_exposures(handles)
            raise
    return handles


def start_materialized_exposures(
    materialized: Any,
    *,
    entry_id: str,
    manifests: dict[str, dict[str, Any]] | None = None,
    conversation_factories: dict[str, Callable[[], Any]] | None = None,
    lifecycle: LifecycleSession | None = None,
) -> list[Any]:
    """run-mas adapter: unwrap compose + instances, then bind."""
    from mas.ctl.executor.mas_session import load_agent_manifest_from_bind

    compose = getattr(materialized, "compose", None)
    inner = getattr(materialized, "materialized", None)
    instances = dict(getattr(inner, "instances", None) or {})
    applications = dict(getattr(getattr(compose, "resolved_infra", None), "applications", None) or {})
    provided = dict(manifests or {})
    binds = getattr(getattr(compose, "bind", None), "agents", None) or ()
    for agent_id in exposure_targets(instances, applications, hosted_agent_ids=[entry_id]):
        if agent_id in provided:
            continue
        if binds:
            loaded = load_agent_manifest_from_bind(compose.bind, agent_id)
            if isinstance(loaded, dict):
                provided[agent_id] = loaded
    return start_hosted_exposures(
        instances,
        applications,
        hosted_agent_ids=[entry_id],
        manifests=provided,
        conversation_factories=conversation_factories,
        infra=getattr(compose, "resolved_infra", None),
        lifecycle=lifecycle,
    )


def expose_agent(
    instance: Any,
    manifest: dict[str, Any],
    endpoint: dict[str, Any],
    *,
    blocking: bool = False,
    control_dir: Path | None = None,
    conversation_factory: Callable[[], Any] | None = None,
    loop: AgentLoop | None = None,
    infra: Any | None = None,
    lifecycle: LifecycleSession | None = None,
    agent_id: str = "",
) -> Any:
    """Create the ``agent_expose`` plugin and serve this instance.

    With a ``loop`` the agent is served by that loop and ``instance`` is unused (pass None): the
    listener, the A2A surface and the conversation id are the same, the task goes to the loop. Without
    one the kernel loop runs it, as before.

    ``blocking=True`` is ``mas-ctl serve`` (process is the server, never
    returns until the listener stops). ``blocking=False`` is interrogation
    next to chat / TUI / run-mas.

    With a ``lifecycle`` session the exposure of ``agent_id`` (default: the manifest name) fires
    ``agent.opened`` and ``agent.closed``. A listener that blocks cannot report when it
    listens: its ``agent.opened`` fires just before it binds, with the card from the plugin's
    ``card_for`` (it needs no listener), so a hook that fails stops it before it listens.
    A background listener fires it once it accepts connections.
    """
    agent_id = agent_id or str((manifest.get("metadata") or {}).get("name") or "")
    from mas.runtime.registry import get_registry

    protocol = str(endpoint.get("protocol") or "").strip()
    if not protocol:
        raise ValueError("Application endpoint requires protocol")
    from mas.ctl.infra.row_issue import row_issue

    if (issue := row_issue(endpoint)) is not None:
        raise RuntimeError(issue)
    plugin_type = protocol
    _refuse_unenforced_pipeline(endpoint)
    exposure = get_registry().create(
        "agent_expose",
        binding={"type": plugin_type},
        endpoint=endpoint,
    )
    if loop is not None:
        handler = make_loop_handler(loop, str((manifest.get("metadata") or {}).get("name") or "agent"))
    else:
        handler = make_runtime_handler(
            instance,
            manifest=manifest,
            control_dir=control_dir,
            conversation_factory=conversation_factory,
            infra=infra,
        )
    if blocking:
        logger.info(
            "agent %r: A2A listening on %s",
            (manifest.get("metadata") or {}).get("name") or "",
            endpoint.get("url") or "",
        )
        try:
            if lifecycle is not None:
                lifecycle.opened(
                    agent_id, url=str(endpoint.get("url") or "") or None, card=_served_card(exposure, manifest)
                )
            if lifecycle is not None:
                _commit_when_listening(lifecycle, agent_id, exposure)
            exposure.serve_blocking(manifest, handler)
            return None
        except BaseException as exc:
            if lifecycle is not None and _is_failure(exc):
                lifecycle.agent_failed(agent_id)
            raise
        finally:
            host = getattr(handler, "host", None)
            if host is not None:
                host.close()
            handler.close_conversations()
            if lifecycle is not None:
                lifecycle.closed(agent_id)
    handle = exposure.serve_background(manifest, handler)
    try:
        _wait_listening(
            handle.host,
            handle.port,
            thread=getattr(handle.server, "thread", None),
            server=handle.server,
        )
    except Exception:
        close_exposures([handle])
        if lifecycle is not None:
            lifecycle.agent_failed(agent_id)
        raise
    url = str(endpoint.get("url") or "").strip() or f"http://{handle.host}:{handle.port}"
    logger.info("agent %r: A2A interrogation listening on %s", (manifest.get("metadata") or {}).get("name") or "", url)
    exposed = _ExposureWithConversations(handle, handler, lifecycle, agent_id)
    if lifecycle is not None:
        try:
            lifecycle.opened(agent_id, url=url, card=_served_card(exposure, manifest))
            lifecycle.commit_opened(agent_id)
        except BaseException:
            exposed.close()
            raise
    return exposed


def _commit_when_listening(lifecycle: Any, agent_id: str, exposure: Any) -> None:
    """A blocking listener cannot say when it listens: commit its hooks once the port accepts connections.

    A listener that never comes up is not committed: its failure or close event aborts the hooks instead.
    """
    host, port = getattr(exposure, "host", None), getattr(exposure, "port", None)
    if not isinstance(host, str) or not isinstance(port, int):
        lifecycle.commit_opened(agent_id)  # no address to probe
        return

    def watch() -> None:
        try:
            _wait_listening(host, port, timeout=30.0)
        except RuntimeError:
            return
        lifecycle.commit_opened(agent_id)

    new_thread(target=watch, daemon=True).start()


def _is_failure(exc: BaseException) -> bool:
    """An error, or an exit with a code (uvicorn exits 1 when it cannot bind); Ctrl-C and a plain exit are a stop."""
    if isinstance(exc, SystemExit):
        return exc.code not in (0, None)
    return isinstance(exc, Exception)


def _served_card(exposure: Any, manifest: dict[str, Any]) -> dict[str, Any] | None:
    """The agent card an exposure plugin serves for ``manifest`` (``card_for``), known before it listens."""
    card_for = getattr(exposure, "card_for", None)
    if not callable(card_for):
        return None
    card = card_for(manifest)
    return card if isinstance(card, dict) else None


def _refuse_unenforced_pipeline(endpoint: dict[str, Any]) -> None:
    """A listen row that names a protocol layer (an identity verifier) the host cannot put in front of its handler.

    The A2A exposure builds the layers its row names itself and puts them above its server, when each is built from
    its own params (``release``). A verifier needs the wallet of the session, which only the program that builds the
    host has, and the MCP host takes its inbound chain from that program too: a verifier named here would never run
    and the listener would serve unverified. Refused, not skipped.
    """
    steps = [step for step in endpoint.get("pipeline") or [] if isinstance(step, dict)]
    if not steps:
        return
    from mas.runtime.layers.compose import layer_id, layer_is_self_contained, layer_role

    hosted = str(endpoint.get("protocol") or "").strip() == "a2a"
    carried = [
        layer_id(step)
        for step in steps
        if layer_role(step) == "protocol"
        and layer_id(step) not in {"a2a", "mcp"}
        and not (hosted and layer_is_self_contained(step))
    ]
    if carried:
        raise ValueError(
            f"listen row {endpoint.get('url') or endpoint.get('protocol')!r} names layer {carried[0]!r}, which "
            "this host cannot put in front of its handler: it would serve callers unverified"
        )


class _ExposureWithConversations:
    """A listener handle that also ends the conversations its handler opened."""

    def __init__(
        self, handle: Any, handler: Any, lifecycle: LifecycleSession | None = None, agent_id: str = ""
    ) -> None:
        self.listener = handle
        self.handler = handler
        self.lifecycle = lifecycle
        self.agent_id = agent_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self.listener, name)

    def close(self) -> None:
        try:
            self.listener.close()
        finally:
            try:
                self.handler.close_conversations()
            finally:
                if self.lifecycle is not None:
                    self.lifecycle.closed(self.agent_id)


@contextmanager
def hosted_exposures(
    instances: dict[str, Any],
    applications: dict[str, dict[str, Any]],
    *,
    hosted_agent_ids: Iterable[str],
    manifests: dict[str, dict[str, Any]] | None = None,
) -> Iterator[list[Any]]:
    handles = start_hosted_exposures(
        instances,
        applications,
        hosted_agent_ids=hosted_agent_ids,
        manifests=manifests,
    )
    try:
        yield handles
    finally:
        close_exposures(handles)


def close_exposures(handles: Iterable[Any]) -> None:
    for handle in handles:
        if handle is None:
            continue
        closer = getattr(handle, "close", None)
        if not callable(closer):
            continue
        try:
            closer()
        except Exception:
            logger.exception("failed to close A2A interrogation listener")


def _wait_listening(
    host: str,
    port: int,
    *,
    thread: Any = None,
    server: Any = None,
    timeout: float = 5.0,
) -> None:
    waiter = getattr(server, "wait_started", None)
    if callable(waiter):  # the server says whether it started, which a connect to a taken port cannot
        try:
            waiter(timeout=max(timeout, 30.0))
        except (OSError, TimeoutError) as exc:
            raise RuntimeError(f"A2A server did not start on {host}:{port}: {exc}") from exc
        return
    probe = "127.0.0.1" if host in _WILDCARD_HOSTS else host
    deadline = time.monotonic() + timeout
    last_exc: OSError | None = None
    while time.monotonic() < deadline:
        if thread is not None and not thread.is_alive():
            raise RuntimeError(f"A2A server thread exited before binding {host}:{port}")
        try:
            with socket.create_connection((probe, int(port)), timeout=0.2):
                return
        except OSError as exc:
            last_exc = exc
            time.sleep(0.05)
    raise RuntimeError(f"A2A server did not listen on {host}:{port}") from last_exc
