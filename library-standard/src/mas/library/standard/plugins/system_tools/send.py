#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One code path for what the model calls and for a Python ``send`` call.

The tools the model gets come from the agent's *send APIs* (``spec.communication.send_api``, plugin type
``send_api``): ``delegate_to_<id>`` per peer, one generic ``send``, or others. Each send API turns a call of its
tools into the same ``send``, which this class executes.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple, Protocol
from weakref import WeakKeyDictionary

from mas.library.standard.lib.comm.delegation_api import WAITING_INTENTS, link_uses, send_api_uses
from mas.library.standard.lib.comm.group_send import GroupSend
from mas.library.standard.lib.comm.headers import merge_headers
from mas.library.standard.lib.comm.payload import intents_honoured_by, services_honoured_by
from mas.library.standard.lib.comm.send_async import asend_via
from mas.library.standard.lib.comm.send_routes import SendFailure, asend_routed
from mas.library.standard.lib.comm.turn_end import (
    BOUND_HEADER,
    END_HEADER,
    FAILURE_CLASS_HEADER,
    TURN_ERROR_HEADER,
    check_end,
    current_turn_id,
    note_end,
)
from mas.library.standard.lib.stack.layer import LinkIdentity
from mas.library.standard.plugins.send_api.builtin import (
    USER_ADDRESS,
    USER_PREFIX,
    DelegateTo,
    Reply,
    Send,
    is_user_address,
)
from mas.runtime.contracts.agent_comm import (
    AgentCommContract,
    AgentCommError,
    Declined,
    PeerBusy,
    SendContext,
    inbound_send,
)
from mas.runtime.contracts.apis import Api, ApiNotDeclared, build_api
from mas.runtime.contracts.delegation import (
    SEND_INTENTS,
    SEND_TOOL_NAME,
    parse_delegate_tool_name,
    reachable_peers,
    unavailable_peers,
)
from mas.runtime.contracts.send_api import (
    ONLY,
    SENDER,
    AddressView,
    Call,
    SendApi,
    build_send_api,
    neighbors,
)
from mas.runtime.contracts.session_handles import current_spec_for_advertise
from mas.runtime.registry.agent_comm_routes import AgentCommRoute
from mas.runtime.system_plugins import CallContext, InstanceSystemPlugin, SessionContext, UnknownSystemToolError

_Prepare = tuple[AgentCommContract, str, str, str]
_SEND_OPTIONAL = frozenset({"correlation_id", "caller_call_id", "context_id", "headers", "context"})


def _same(value: Any) -> Any:
    """A door that only lets a value through: the gate is the declaration, the value is the host's."""
    return value


class _LinkDoor(NamedTuple):
    """The delegation API handed to one link, and the sender it hands the link (none when it did not declare it)."""

    api: Api
    sender: Callable[[str], str]


def _no_sender(_sender: str) -> str:
    return ""


class SendToolContext(Protocol):
    """What the send tool reads. Separate from ``EngineToolContext``.

    Delegator and spawner plugins keep the spawn-and-turn facade and do not
    receive the comm bus through that protocol.
    """

    @property
    def agent_id(self) -> str: ...

    @property
    def manifest(self) -> dict[str, Any] | None: ...

    @property
    def agent_comm(self) -> Any: ...

    @property
    def agent_comm_routes(self) -> dict[str, Any] | None: ...

    @property
    def delegation_peer_descriptions(self) -> dict[str, str] | None: ...

    @property
    def send_peer_descriptions(self) -> dict[str, str] | None: ...


@dataclass(frozen=True)
class _SendCtx:
    """Typed view of SendToolContext fields the send tool reads."""

    agent_id: str = ""
    manifest: dict[str, Any] | None = None
    comm: AgentCommContract | None = None
    routes: dict[str, AgentCommRoute] | None = None
    peer_descriptions: dict[str, str] | None = None

    @classmethod
    def of(cls, ctx: SendToolContext | None) -> "_SendCtx":
        if ctx is None:
            return cls()
        descriptions = getattr(ctx, "delegation_peer_descriptions", None)
        if descriptions is None:
            descriptions = getattr(ctx, "send_peer_descriptions", None)
        raw = getattr(ctx, "manifest", None)
        routes = getattr(ctx, "agent_comm_routes", None)
        return cls(
            agent_id=str(getattr(ctx, "agent_id", "") or ""),
            manifest=raw if isinstance(raw, dict) else None,
            comm=getattr(ctx, "agent_comm", None),
            routes=routes if isinstance(routes, dict) else None,
            peer_descriptions=descriptions if isinstance(descriptions, dict) else None,
        )


def _same_fabric(comm: Any, route: AgentCommRoute) -> bool:
    """True when *comm* and the route ride the same stack.

    ``fabric_id`` is set by the session's stack handle. Kind alone is not
    enough: two links on different stacks are different fabrics. A handler
    that is not a ``LinkIdentity`` (the in-process default link) says nothing about its fabric.
    """
    if comm is None:
        return False
    if comm is route.handler:
        return True
    if not isinstance(comm, LinkIdentity) or not isinstance(route.handler, LinkIdentity):
        return False
    if comm.fabric_id is not None or route.handler.fabric_id is not None:
        return comm.fabric_id == route.handler.fabric_id
    if not comm.plugin_id or comm.plugin_id != str(route.kind):
        return False
    if comm.endpoint and route.handler.endpoint:
        return comm.endpoint == route.handler.endpoint
    return True


def _accepted_kwargs(fn: Any) -> frozenset[str]:
    if not callable(fn):
        return frozenset()
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return frozenset()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return _SEND_OPTIONAL
    return frozenset(name for name in _SEND_OPTIONAL if name in params)


class SendTool:
    """Execute ``delegate_to_*``. ``send`` is not advertised to the model."""

    # It hands work to peers that already exist and starts no child of its own: no spawn or depth ceiling to keep.
    USES: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        *,
        comm: AgentCommContract | None = None,
        routes: dict[str, AgentCommRoute] | None = None,
        allowed_peers: Sequence[str] | None = None,
        apis: Sequence[SendApi] | None = None,
    ) -> None:
        self._comm = comm
        self._routes = dict(routes or {})
        self._allowed = frozenset(str(peer) for peer in (allowed_peers or ()) if str(peer).strip())
        self._apis = list(apis) if apis is not None else None
        self._default: list[SendApi] | None = None
        self._descriptions: dict[str, str] = {}
        self.live: Callable[[], Mapping[str, str]] | None = None  # live subagent ids -> description, set by the host
        self.live_groups: Callable[[], Mapping[str, Sequence[str]]] | None = None  # group -> live subagent ids
        # (to, sender, text, failed=, failure_class=) put in the run's user mailbox; ``failed``: it tells of a turn
        # that failed, ``failure_class``: of what class
        self.answers: Callable[..., None] | None = None
        self._accepted: WeakKeyDictionary[Any, dict[str, frozenset[str]]] = WeakKeyDictionary()
        self._groups = GroupSend()
        self._doors: dict[tuple[int, str], tuple[Any, Any]] = {}  # (id of a plugin, its kind) -> (it, its door)
        self._patterns: tuple[SendApi, ...] | None = None
        #: Params of the ``fallback`` layer for a peer reached by several links (max_routes, on, deadline_s); None
        #: takes the ones the route carries (the manifest's ``fallback`` step).
        self.fallback: Mapping[str, Any] | None = None

    def set_routes(self, routes: dict[str, AgentCommRoute]) -> None:
        self._routes = dict(routes)

    def configure(
        self,
        *,
        comm: AgentCommContract | None,
        routes: dict[str, AgentCommRoute] | None,
        allowed_peers: Sequence[str] | None,
        apis: Sequence[SendApi] | None = None,
    ) -> None:
        """Wire the link, routes, peers and send APIs into an instance built before they were known."""
        self._comm = comm
        self._routes = dict(routes or {})
        self._allowed = frozenset(str(peer) for peer in (allowed_peers or ()) if str(peer).strip())
        self._apis = list(apis) if apis is not None else None

    def adopt_wiring(self, other: SendTool) -> None:
        """Take the wiring of another send tool, so one instance serves the engine and the plugin."""
        self.configure(comm=other._comm, routes=other._routes, allowed_peers=other._allowed, apis=other._apis)
        self.live = other._live  # read lazily: the spawner may be wired after this copy
        self.live_groups = other._live_groups
        self.answers = other.answers

    def _live(self) -> Mapping[str, str]:
        return dict(self.live()) if self.live is not None else {}

    def _live_groups(self) -> dict[str, tuple[str, ...]]:
        return {g: tuple(m) for g, m in (self.live_groups() if self.live_groups is not None else {}).items() if m}

    def _view(
        self, manifest: Mapping[str, Any] | None, agent_id: str, descriptions: Mapping[str, str] | None = None
    ) -> AddressView:
        """The agent's address view: its neighbors, and the subagents it keeps alive (an address each, one group)."""
        if descriptions:  # given when the tools are listed; a call later has none: ``roster`` answers with these
            self._descriptions = dict(descriptions)
        base = neighbors(manifest, agent_id=agent_id, descriptions=descriptions or self._descriptions)
        live = self._live()
        groups = dict(base.groups)
        for group, members in self._live_groups().items():
            groups.setdefault(group, members)
        peers = (*base.peers, *(a for a in live if a not in base.peers))
        # agents that are not peers: offered only by an entry's `peers`
        others = tuple(a for a in self._routes if a != agent_id and a not in peers)
        return AddressView(peers, groups, {**base.descriptions, **live}, others, base.generated)

    def offers(self, tool_name: str) -> bool:
        """True for the tool names this instance lists: a send API owns the name (and a delegate_to names a peer).

        That is ``list_tools`` / claims, not an execute lock. ``send`` still
        delivers if a pattern or Python calls it with another dest.
        """
        target = parse_delegate_tool_name(tool_name)
        if target is not None and target not in self._allowed and target not in self._live():
            return False
        return any(api.owns(tool_name) for api in self._send_api_for(None))

    def _send_api_for(self, manifest: dict | None) -> list[SendApi]:
        """The wired send APIs; before any were wired, the ones the manifest's spec names."""
        if self._apis is not None and (self._apis or manifest is not None):
            return self._apis
        if manifest is None:  # a name to look up with no spec at hand: the default send API, which a
            # pattern calls even when ``delegation_style: none`` lists no tool to the model
            if self._default is None:
                self._default = build_send_api(None)
            return self._default
        return build_send_api(manifest.get("spec"))

    def reset_session(self) -> None:
        self._groups.reset()

    def collect_tool_specs(
        self,
        manifest: dict | None,
        *,
        agent_id: str | None = None,
        peer_descriptions: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """The tools the apis offer for this agent's address view."""
        view = self._view(manifest, agent_id or "", peer_descriptions)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for api in self._send_api_for(manifest):
            for spec in api.tools(view, manifest):
                if spec["name"] not in seen:
                    seen.add(spec["name"])
                    out.append(spec)
        return out

    def collect_openai_tools(
        self,
        manifest: dict | None,
        *,
        agent_id: str | None = None,
        peer_descriptions: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {"type": "function", "function": {k: v for k, v in spec.items() if k != "semantics"}}
            for spec in self.collect_tool_specs(manifest, agent_id=agent_id, peer_descriptions=peer_descriptions)
        ]

    def list_tools(
        self,
        *,
        ctx: SendToolContext | None = None,
        manifest: dict | None = None,
    ) -> list[dict[str, Any]]:
        view = _SendCtx.of(ctx)
        doc = manifest if manifest is not None else view.manifest
        return self.collect_tool_specs(doc, agent_id=view.agent_id or None)

    def on_collect_tools(self, *, ctx: SendToolContext | None = None) -> list[dict[str, Any]]:
        view = _SendCtx.of(ctx)
        manifest = view.manifest
        running = current_spec_for_advertise(ctx)
        if manifest is not None and running:
            manifest = {**manifest, "spec": running}  # the peers the running spec still offers
        return self.collect_tool_specs(
            manifest,
            agent_id=view.agent_id or None,
            peer_descriptions=view.peer_descriptions,
        )

    def is_delegate_tool(self, tool_name: str) -> bool:
        return parse_delegate_tool_name(tool_name) is not None

    def _pattern_api(self, tool_name: str) -> SendApi | None:
        """The call a design pattern or a turn end makes (``delegate_to_<id>``, ``send``, ``reply``), offered to the
        model or not."""
        if self._patterns is None:
            self._patterns = (DelegateTo(), Send(), Reply())
        for api in self._patterns:
            if api.owns(tool_name):
                return api
        return None

    def is_send_tool(self, tool_name: str) -> bool:
        return (
            tool_name == SEND_TOOL_NAME
            or any(api.owns(tool_name) for api in self._send_api_for(None))
            or self._pattern_api(tool_name) is not None
        )

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool:
        return any(api.owns(tool_name) for api in self._send_api_for(None))

    def _resolve(
        self,
        target_agent_id: str,
        *,
        ctx: SendToolContext | None = None,
    ) -> tuple[AgentCommContract, str]:
        view = _SendCtx.of(ctx)
        routes = view.routes or self._routes
        comm = view.comm if view.comm is not None else self._comm
        route = routes.get(target_agent_id)
        if route is not None:
            if _same_fabric(comm, route):
                self._inspect(comm)
                return comm, route.kind
            self._inspect(route.handler)
            return route.handler, route.kind
        if comm is None:
            raise AgentCommError("send has no communication plugin")
        self._inspect(comm)
        return comm, "local-bus"

    @staticmethod
    def link_doors() -> dict[str, Callable[..., Any]]:
        """The host's own function behind each delegation API of a link (what the kit checks the gate against)."""
        doors: dict[str, Callable[..., Any]] = dict.fromkeys(
            ("delegation.headers", "delegation.sender", "delegation.answer"), _same
        )
        doors["delegation.send"] = doors["delegation.send_wait"] = asend_via
        return doors

    def _link_door(self, link: Any) -> _LinkDoor:
        """The delegation API of a link, built once from what it declared. Everything a link carries goes through it."""
        held = self._doors.get((id(link), "agent_comm"))
        if held is not None and held[0] is link:
            return held[1]
        uses = link_uses(link)
        api = build_api("agent_comm", type(link).__name__, uses, self.link_doors())
        door = _LinkDoor(api, api.delegation.sender if "delegation.sender" in uses else _no_sender)
        self._doors[(id(link), "agent_comm")] = (link, door)
        return door

    def delegation_doors(self) -> dict[str, Callable[..., Any]]:
        """The host's own function behind each delegation API of a send API (what the kit checks the gate against)."""
        return {
            "delegation.send": self.asend,
            "delegation.send_wait": self.asend,
            "delegation.answer": _same,
            "delegation.group": _same,
        }

    def _send_door(self, plugin: SendApi) -> Api:
        """The delegation API of a send API plugin, built once from what it declared."""
        held = self._doors.get((id(plugin), "send_api"))
        if held is not None and held[0] is plugin:
            return held[1]
        api = build_api("send_api", type(plugin).__name__, send_api_uses(plugin), self.delegation_doors())
        self._doors[(id(plugin), "send_api")] = (plugin, api)
        return api

    def _inspect(self, communication: Any) -> dict[str, frozenset[str]]:
        try:
            cached = self._accepted.get(communication)
        except TypeError:
            cached = None
        if cached is not None:
            return cached
        send_fn = getattr(communication, "send", None)
        asend_fn = getattr(communication, "asend", None)
        names = {
            "send": _accepted_kwargs(send_fn),
            "asend": (_accepted_kwargs(asend_fn) if callable(asend_fn) else _accepted_kwargs(send_fn)),
        }
        try:
            self._accepted[communication] = names
        except TypeError:
            pass
        return names

    def _prepare(
        self,
        target_agent_id: str,
        message: object,
        *,
        intent: str = "task",
        service: str = "",
        ctx: SendToolContext | None = None,
    ) -> _Prepare | str:
        target = str(target_agent_id or "").strip()
        if not target:
            return "[send] missing target"
        if not isinstance(message, str):
            return "[send] message must be a string"
        payload = message.strip()
        if not payload:
            return f"[send] missing message for {target!r}"
        kind = str(intent or "task").strip().lower() or "task"
        if kind not in SEND_INTENTS:
            return f"[send] unknown intent {intent!r}"
        if target in unavailable_peers(current_spec_for_advertise(ctx)):
            return f"[send] peer {target!r} is declared but unavailable right now"
        communication, protocol = self._resolve(target, ctx=ctx)
        if kind not in intents_honoured_by(communication):
            return f"[send] intent {kind!r} is not supported on this link"
        if service and service not in services_honoured_by(communication):
            return f"[send] service {service!r} is not supported on this link"
        return communication, protocol, payload, kind

    def _send_kwargs(
        self,
        communication: Any,
        method: str,
        *,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
        headers: dict[str, str] | None,
        intent: str,
        service: str = "",
        mode: str = "",
        sender: str = "",
        message_id: str = "",
    ) -> dict[str, Any]:
        accepted = self._inspect(communication)[method]
        extra: dict[str, Any] = {}
        outgoing = merge_headers(headers)
        if "correlation_id" in accepted:
            extra["correlation_id"] = correlation_id
        if "caller_call_id" in accepted:
            extra["caller_call_id"] = caller_call_id
        if "context_id" in accepted:
            extra["context_id"] = context_id
        if "context" in accepted:
            extra["context"] = SendContext(
                intent=intent, headers=outgoing, mode=mode, sender=sender, message_id=message_id, service=service
            )
        if "headers" in accepted:
            extra["headers"] = outgoing
        return extra

    async def asend(
        self,
        target_agent_id: str,
        message: str,
        *,
        intent: str = "task",
        service: str = "",
        mode: str = "",
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        message_id: str = "",
        via: Api | None = None,
        ctx: SendToolContext | None = None,
    ) -> str:
        """Send to a peer, or to a group name: the sender's communication pattern decides who receives it.

        ``via`` is the delegation API of the send API plugin whose call this is (none for a send that is not a
        plugin's): a send to a group needs the plugin to have declared ``delegation.group``.

        ``message_id`` fixes the id of the message, so a send repeated with it is dropped by the receiver."""
        target = str(target_agent_id or "").strip()
        view = _SendCtx.of(ctx)
        ends = END_HEADER in (headers or {})
        try:
            if check_end(view.agent_id, target, headers):  # a resumed turn makes its termination again: drop it
                return "delivered"
        except AgentCommError as exc:  # the model reads why the send was refused
            return f"[send] {exc}"
        if ends:
            message_id = message_id or current_turn_id(view.agent_id)
        if not target and ends:  # the turn ends and no one in particular is named
            return "ended"
        if is_user_address(target):
            if self.answers is None:
                return "[send] there is no user mailbox in this run"
            marks = headers or {}  # a request at its bound is how a ring ends: not a failure of the run
            failed = TURN_ERROR_HEADER in marks and BOUND_HEADER not in marks
            self.answers(
                target, view.agent_id, message, failed=failed, failure_class=marks.get(FAILURE_CLASS_HEADER, "")
            )
            return "delivered"
        fallback = (view.manifest or {}).get("spec") if view.manifest else None
        spec = current_spec_for_advertise(ctx, fallback if isinstance(fallback, dict) else None)
        live = self._live()
        comm = spec.get("communication") or {}
        declared = comm.get("groups") or {}
        added = {g: list(m) for g, m in self._live_groups().items() if g not in declared}
        if added:  # kept subagents are reachable peers of this send, and their groups are groups of it
            known = {str(p.get("id")) if isinstance(p, Mapping) else str(p) for p in comm.get("peers") or []}
            peers = [*(comm.get("peers") or []), *({"id": m} for m in live if m not in known)]
            spec = {**spec, "communication": {**comm, "peers": peers, "groups": {**declared, **added}}}
        if target not in reachable_peers({"spec": spec}) and target not in live:
            members = self._groups.members(spec, target)
            if members is not None:
                if via is not None:  # a plugin's call that fans out to a group: it must have declared that
                    try:
                        via.delegation.group(target)
                    except ApiNotDeclared as exc:
                        return f"[send] {exc}"

                def send_one(member: str) -> Any:
                    return self.asend(
                        member,
                        message,
                        intent=intent,
                        service=service,
                        mode=mode,
                        correlation_id=correlation_id,
                        caller_call_id=caller_call_id,
                        context_id=context_id,
                        headers=headers,
                        message_id=message_id,
                        ctx=ctx,
                    )

                return await self._groups.send(target, members, spec, send_one, key=context_id or message)
        prepared = self._prepare(target_agent_id, message, intent=intent, service=service, ctx=ctx)
        if isinstance(prepared, str):
            return prepared
        communication, protocol, payload, kind = prepared
        deliver = dict(
            target_agent_id=target_agent_id,
            payload=payload,
            kind=kind,
            headers=headers,
            service=service,
            mode=mode,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            message_id=message_id,
            sender_id=view.agent_id,
        )
        route = self._route_of(target, ctx=ctx)
        if route is not None and route.alternates:
            return await self._asend_routed(route, deliver)
        try:
            return await self._deliver(communication, **deliver)
        except Exception as exc:  # noqa: BLE001 - a link's refusal is the answer; anything else is not ours
            text = self._refusal(exc, target_agent_id, protocol)
            if text is None:
                raise
            return text

    def _route_of(self, target: str, *, ctx: SendToolContext | None = None) -> AgentCommRoute | None:
        view = _SendCtx.of(ctx)
        return (view.routes or self._routes).get(target)

    @staticmethod
    def _refusal(exc: Exception, target_agent_id: str, protocol: str) -> str | None:
        """The text the model reads for a send that a link refused or could not carry; ``None`` for any other error."""
        if isinstance(exc, ApiNotDeclared):
            return f"[send] {exc}"
        if isinstance(exc, Declined):
            if isinstance(exc, PeerBusy):  # the text a busy peer always had
                return f"[send] agent {target_agent_id!r} via {protocol} failed: {exc}"
            return f"[send] declined: {exc.reason}"
        if isinstance(exc, AgentCommError):
            return f"[send] agent {target_agent_id!r} via {protocol} failed: {exc}"
        if isinstance(exc, KeyError):
            return f"[send] agent {target_agent_id!r} not available on bus"
        if isinstance(exc, RuntimeError):
            return f"[send] agent {target_agent_id!r} failed: {exc}"
        return None

    async def _asend_routed(self, route: AgentCommRoute, deliver: dict[str, Any]) -> str:
        """Send through the links of a peer that has several, the best first and a fallback to the next."""
        target = str(deliver["target_agent_id"])
        protocols = {link.provider: link.kind for link in route.chain()}

        async def hop(link: AgentCommRoute) -> str:
            self._inspect(link.handler)
            try:
                return await self._deliver(link.handler, **deliver)
            except (ApiNotDeclared, Declined) as exc:  # the peer's answer: no other link is asked
                text = self._refusal(exc, target, link.kind)
                assert text is not None
                return text

        try:
            return await asend_routed(
                route,
                hop,
                payload=deliver["payload"],
                correlation_id=int(deliver["correlation_id"] or 0),
                idempotent=bool(deliver["message_id"]),  # a repeated id is dropped by the receiver
                fallback=self.fallback if self.fallback is not None else route.fallback,
            )
        except SendFailure as failed:
            cause = failed.cause
            text = (
                self._refusal(cause, target, protocols.get(failed.route, route.kind))
                if isinstance(cause, Exception)
                else None
            )
            return text or f"[send] agent {target!r} via {protocols.get(failed.route, route.kind)} failed: {cause}"

    async def _deliver(
        self,
        communication: Any,
        *,
        target_agent_id: str,
        payload: str,
        kind: str,
        headers: dict[str, str] | None,
        service: str,
        mode: str,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
        message_id: str,
        sender_id: str,
    ) -> str:
        """The message through one link. What the link refuses or fails at is raised."""
        link = self._link_door(communication)
        if headers:  # what this message carries must be what the link declared it carries: refused, never left out
            headers = link.api.delegation.headers(headers)
        method = "asend" if callable(getattr(communication, "asend", None)) else "send"
        extra = self._send_kwargs(
            communication,
            method,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            headers=headers,
            intent=kind,
            service=service,
            mode=mode,
            sender=link.sender(sender_id),
            message_id=message_id,
        )
        door = link.api.delegation.send_wait if kind in WAITING_INTENTS else link.api.delegation.send
        return await door(communication, target_agent_id, payload, **extra)

    async def aprobe(self, peer: str, *, ctx: SendToolContext | None = None) -> bool | None:
        """Check that *peer* answers, through its link. Raises when it does not; ``None`` when its link has no probe."""
        communication, _protocol = self._resolve(str(peer).strip(), ctx=ctx)
        probe = getattr(communication, "aprobe", None)
        if not callable(probe):
            return None
        await probe(str(peer).strip())
        return True

    async def adelegate(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> str:
        return await self.asend(
            target_agent_id,
            task,
            intent="task",
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
        )

    def _owner(self, tool_name: str) -> SendApi:
        """The send API plugin whose tool this is (an offered one, or the one a pattern's call stands for)."""
        for api in self._send_api_for(None):
            if api.owns(tool_name):
                return api
        pattern = self._pattern_api(tool_name)
        if pattern is None:
            raise UnknownSystemToolError(tool_name)
        return pattern

    def _args_to_send(self, tool_name: str, arguments: dict[str, Any] | None) -> Call | str:
        """The send a tool call stands for. The model does not choose ``context_id``: the session's own ids are used."""
        args = dict(arguments or {})
        for api in self._send_api_for(None):
            if api.owns(tool_name):
                return api.resolve(tool_name, args)
        pattern = self._pattern_api(tool_name)
        if pattern is not None:  # a pattern's call: not offered to the model, so not limited by its entries
            return pattern.resolve(tool_name, args)
        return f"[send] not a send tool: {tool_name!r}"

    def _bind(self, kind: str, tool_name: str, ctx: SendToolContext | None, ends: bool = False) -> str:
        """The address a bound socket stands for, or a ``[send]`` refusal.

        ``ONLY``: the one address of the view the send API offers (a point-to-point channel). ``SENDER``: whoever sent
        the message that started this turn; an agent outside the view is answered at the run's user; any other sender
        is a user of a multiparty channel, answered in the run's mailbox at ``user:<sender>`` so each user gets their
        own reply; with no inbound message the mailbox is ``user``.
        """
        view = _SendCtx.of(ctx)
        manifest = view.manifest
        running = current_spec_for_advertise(ctx)
        if manifest is not None and running:
            manifest = {**manifest, "spec": running}
        addresses = self._view(manifest, view.agent_id, view.peer_descriptions)
        if kind == ONLY:
            api = next((a for a in self._send_api_for(None) if a.owns(tool_name)), None)
            shown = (api.select(addresses) if api is not None else addresses).addresses
            if not shown and ends:  # a send that ends the turn of an agent with no address names no one
                return ""
            return shown[0] if len(shown) == 1 else "[send] more than one address: name one in `to`"
        record = inbound_send()
        who = record.sender if record is not None else ""
        if who in addresses.addresses:
            return who
        if who in self._routes:  # an agent this one cannot address answers the run's user, not "user:<agent>"
            return USER_ADDRESS
        return f"{USER_PREFIX}{who}" if who else USER_ADDRESS  # always prefixed: a name like ``user:bob`` is not bob

    def offers_api_tool(self, tool_name: str) -> bool:
        return any(api.owns(tool_name) for api in self._send_api_for(None))

    def _outside_view(self, target: str, ctx: SendToolContext | None) -> str:
        """Refuse a model-chosen address outside the agent's view (peers, groups) and not named by an entry's ``to``."""
        manifest = getattr(ctx, "manifest", None)
        if manifest:
            view = self._view(manifest, getattr(ctx, "agent_id", "") or "")
            offered = [api.select(view) for api in self._send_api_for(None)]
            known = set(view.addresses).union(*(v.addresses for v in offered))
        elif self._allowed:
            known = set(self._allowed) | set(self._live())
        else:
            return ""
        return "" if target in known else f"[send] {target!r} is not an address this agent can send to"

    async def acall_delegate_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        headers: Mapping[str, str] | None = None,
        ctx: SendToolContext | None = None,
    ) -> str:
        """Execute a send API tool call. ``headers`` go on the message (the caller's own marks, never the model's)."""
        if not self.is_send_tool(tool_name):
            return f"[send] not a send tool: {tool_name!r}"
        for api in self._send_api_for(None):
            if api.owns(tool_name):
                view = _SendCtx.of(ctx)
                manifest = view.manifest
                running = current_spec_for_advertise(ctx)
                if manifest is not None and running:
                    manifest = {**manifest, "spec": running}
                answered = api.answer(
                    tool_name, dict(arguments or {}), self._view(manifest, view.agent_id, view.peer_descriptions)
                )
                if answered is not None:
                    try:
                        return self._send_door(api).delegation.answer(answered)
                    except ApiNotDeclared as exc:  # it answered without sending, and did not declare that
                        return f"[send] {exc}"
                break
        parsed = self._args_to_send(tool_name, arguments)
        if isinstance(parsed, str):
            return parsed
        bound = parsed.target in (SENDER, ONLY)
        if bound:
            resolved = self._bind(parsed.target, tool_name, ctx, parsed.ends)
            if resolved.startswith("[send]"):
                return resolved
            parsed = Call(resolved, parsed.message, parsed.intent, parsed.ends, parsed.service)
        offered = self.offers_api_tool(tool_name) and not bound and not is_user_address(parsed.target)
        refused = self._outside_view(parsed.target, ctx) if offered else ""
        if refused:
            return refused
        marks = {**(headers or {}), **({END_HEADER: "1"} if parsed.ends else {})} or None
        sender = _SendCtx.of(ctx).agent_id
        message_id = current_turn_id(sender) if parsed.ends else ""
        source = self._owner(tool_name)
        api = self._send_door(source)  # the plugin's call is carried out only through what it declared
        deliver = api.delegation.send_wait if parsed.intent in WAITING_INTENTS else api.delegation.send
        try:
            result = await deliver(
                parsed.target,
                parsed.message,
                intent=parsed.intent,
                service=parsed.service,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                headers=marks,
                message_id=message_id,
                ctx=ctx,
                via=api,  # a send that fans out to a group is gated at the fan-out
            )
        except ApiNotDeclared as exc:
            return f"[send] {exc}"
        if not str(result).startswith("[send]"):  # the termination is the sender's: recorded whatever the transport
            note_end(sender, parsed.target, parsed.intent, message_id, marks)
        return result

    acall_send_tool = acall_delegate_tool

    async def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> str:
        return await self.acall_delegate_tool(
            tool_name,
            arguments,
            correlation_id=int(kwargs.get("correlation_id") or 0),
            caller_call_id=str(kwargs.get("caller_call_id") or ""),
            ctx=kwargs.get("ctx"),
        )

    async def acall(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        *,
        ctx: SendToolContext | None = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str:
        return await self.acall_delegate_tool(
            tool_name,
            arguments,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            ctx=ctx,
        )


class SendPlugin(InstanceSystemPlugin):
    """System plugin for ``send``. The model still sees ``delegate_to_<id>``.

    The bound :class:`SendTool` is the engine's delegation: ``configure`` (or ``adopt_wiring``) gives it
    the link and the leftover ``delegate_to_<peer>`` names it offers. Those names are what the
    model may see. ``send`` still delivers when a pattern or Python calls it.
    """

    name = "send"

    def make_instance(self, session: SessionContext | None) -> SendTool:
        return SendTool()

    def snapshot(self, state: object) -> Mapping[str, Any]:
        """The group send counters, so a restored run goes on with the rotation where it was."""
        return {"group_sent": dict(state._groups.sent)} if isinstance(state, SendTool) else {}

    def restore(self, snapshot: Mapping[str, Any]) -> object:
        if not isinstance(self._bound, SendTool):
            raise RuntimeError(f"{type(self).__name__}.restore called before bind")
        self._bound._groups.restore(snapshot.get("group_sent"))
        return self._bound

    def claims(self, tool: str, *, state: object, ctx: Any | None = None) -> bool:
        return isinstance(state, SendTool) and state.offers(tool)

    async def acall(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        state: object,
        context: CallContext,
    ) -> Any:
        if not isinstance(state, SendTool) or not state.offers(tool):
            raise UnknownSystemToolError(tool)
        return await state.acall(
            tool,
            dict(args),
            ctx=context.ctx,
            correlation_id=context.correlation_id,
            caller_call_id=context.caller_call_id,
        )
