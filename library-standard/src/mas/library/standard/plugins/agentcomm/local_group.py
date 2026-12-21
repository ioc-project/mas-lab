#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""In-process group-capable agent_comm link with hierarchical names."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import random
import threading
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

from mas.library.standard.lib.comm.capabilities import capability_set
from mas.library.standard.lib.comm.context import outgoing_context
from mas.library.standard.lib.comm.delegation_api import LINK_USES
from mas.library.standard.lib.comm.headers import bound_headers, merge_headers
from mas.library.standard.lib.comm.local_link import LocalLinkBase
from mas.library.standard.lib.comm.message import bound_envelope, message_envelope
from mas.library.standard.lib.comm.names import instance_name, namespace_of, parse_name, require_instance_name
from mas.library.standard.lib.comm.payload import (
    MAX_MESSAGE_SIZE,
    PUBLISH_INTENT,
    STEER_INTENT,
    check_message_size,
    dispatch_steer,
    inbound_payload,
    normalize_send_intent,
    require_honoured_intent,
    send_result,
)
from mas.library.standard.lib.comm.receive_host import SEEN_LIMIT, bind_host_loop, ensure_receive_host
from mas.library.standard.lib.comm.send_context import align_send
from mas.library.standard.lib.stack.layer import ChainMember
from mas.runtime.aio import acall
from mas.runtime.boundary.agentcomm.carried import UNSUPPORTED, CarriedRefusal, Offer, Profile, Receiver
from mas.runtime.boundary.agentcomm.protocol import AgentCommContract, AgentCommError, SendContext
from mas.runtime.boundary.control.contract import ControlContract
from mas.runtime.boundary.receive_api import Envelope, InboxHost
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.runtime.state.registry import plugin_map_name

OnRequestFn = Callable[..., str | Awaitable[str]]
RunTurnFn = Callable[[str, str, int, str, str], Awaitable[str]]

_log = logging.getLogger(__name__)


@dataclass
class _Channel:
    name: str
    key: str
    namespace: str
    members: set[str]
    moderator: str
    closed: bool = False
    history: list[Envelope] = field(default_factory=list)


Wire = dict[str, str | int | float | None | dict[str, str] | dict[str, str | int]]
"""An envelope as a checkpoint holds it: its scalar fields and its headers, as the link keeps them."""

# Headers that carry a credential. A checkpoint is a file people copy: these are not written into it.
_CREDENTIAL_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api-key", "x-auth-token"}
)


def _to_wire(envelope: Envelope) -> Wire:
    """An envelope as plain data: no credential header. A bag of carried state is written only when there is one."""
    wire: Wire = {
        "id": envelope.id,
        "session": envelope.session,
        "sender": envelope.sender,
        "recipient": envelope.recipient,
        "sent_at": envelope.sent_at,
        "body": envelope.body,
        "fields": {str(key): str(value) for key, value in envelope.fields.items()},
        "headers": {
            str(name): str(item)
            for name, item in envelope.headers.items()
            if str(name).lower() not in _CREDENTIAL_HEADERS
        },
    }
    if envelope.carried:
        wire["carried"] = dict(envelope.carried)
    return wire


def _from_wire(wire: Wire) -> Envelope:
    headers = wire.get("headers") or {}
    fields = wire.get("fields") or {}
    carried = wire.get("carried") or {}
    return Envelope(
        id=str(wire.get("id") or ""),
        session=str(wire.get("session") or ""),
        sender=str(wire.get("sender") or ""),
        recipient=str(wire.get("recipient") or ""),
        sent_at=float(wire.get("sent_at") or 0),
        body=str(wire.get("body") or ""),
        fields=dict(fields) if isinstance(fields, dict) else {},
        headers=dict(headers) if isinstance(headers, dict) else {},
        carried=dict(carried) if isinstance(carried, dict) else {},
    )


@dataclass
class _ChannelRow:
    name: str = ""
    key: str = ""
    namespace: str = ""
    moderator: str = ""
    members: set[str] = field(default_factory=set)
    closed: bool = False
    history: list[Wire] = field(default_factory=list)


@dataclass
class LinkState(PluginState):
    """What one link holds that a restart would lose: its anycast stickiness, the channels it
    moderates (members and history) and the fabric's id counter.

    Filled from the live link when a checkpoint is taken and applied to it after a load (the hot path writes nothing).
    ``seq`` never goes back: ids stay unique on a fabric other sessions keep using.
    """

    seq: int = state_field(0, cumulative=True, merge="max")
    origin: str = state_field("")
    sticky: dict[str, str] = state_field(default_factory=dict)
    channels: dict[str, _ChannelRow] = state_field(default_factory=dict)
    link: Any = field(default=None, repr=False, compare=False)
    own_origin: str = field(default_factory=lambda: uuid.uuid4().hex, repr=False, compare=False)

    def before_snapshot(self) -> None:
        link = self.link
        self.seq = link.fabric._seq
        self.origin = self.own_origin
        self.sticky = dict(link._sticky)
        self.channels = {
            key: _ChannelRow(
                name=channel.name,
                key=channel.key,
                namespace=channel.namespace,
                moderator=channel.moderator,
                members=set(channel.members),
                closed=channel.closed,
                history=[_to_wire(item) for item in channel.history],
            )
            for key, channel in link.fabric.channels.items()
            if channel.moderator == link.name
        }

    def after_restore(self) -> None:
        link = self.link
        fabric = link.fabric
        fabric._seq = max(fabric._seq, self.seq)
        link._sticky = dict(self.sticky)
        for key in [key for key, channel in fabric.channels.items() if channel.moderator == link.name]:
            del fabric.channels[key]
        for key, row in self.channels.items():
            fabric.channels[key] = _Channel(
                name=row.name,
                key=row.key,
                namespace=row.namespace,
                members=set(row.members),
                moderator=row.moderator,
                closed=row.closed,
                history=[_from_wire(item) for item in row.history],
            )


class LocalGroupFabric:
    """Shared in-process fabric. A session injects one; there is no process registry.

    A stack whose bottom layer is ``local-group`` creates one fabric and
    passes it to every agent. A binding with only ``params.name`` builds a
    private fabric, so two such links cannot talk.
    """

    def __init__(
        self,
        *,
        history_limit: int = 4096,
        overflow: str = "reject",
        max_message_size: int = MAX_MESSAGE_SIZE,
        seed: int | None = 0,
        deterministic: bool = True,
    ) -> None:
        if overflow not in {"reject", "drop_oldest"}:
            raise ValueError(f"unknown overflow policy {overflow!r}")
        self.history_limit = history_limit
        self.overflow = overflow
        self.max_message_size = max_message_size
        self.deterministic = deterministic
        self.nodes: dict[str, LocalGroupAgentComm] = {}
        self.channels: dict[str, _Channel] = {}
        self.host: Any = None
        self._seq = 0
        self._rng = random.Random(seed if deterministic else None)

    def start(self) -> None:
        """Nothing to open: the fabric is in-process. Present so a stack can own it as a shared service."""

    def close(self) -> None:
        """Forget every link, channel, and inbox still registered."""
        self.nodes.clear()
        self.channels.clear()
        self.host = None

    def register(self, link: LocalGroupAgentComm) -> None:
        if link.name in self.nodes:
            raise AgentCommError(f"duplicate name {link.name!r}")
        self.nodes[link.name] = link

    def unregister(self, link: LocalGroupAgentComm) -> None:
        self.nodes.pop(link.name, None)
        for key, channel in list(self.channels.items()):
            if channel.moderator == link.name:
                del self.channels[key]
            else:
                channel.members.discard(link.name)

    def next_id(self) -> str:
        self._seq += 1
        return f"{self._seq:08d}"

    def pick(self, names: list[str]) -> str:
        ordered = sorted(names)
        return ordered[self._rng.randrange(len(ordered))]

    def dispatch_turn(
        self,
        agent_id: str,
        text: str,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> Any:
        """The bound turn of the named peer. Short and long names both resolve."""
        key = str(agent_id)
        peer = self.nodes.get(key)
        if peer is None:
            for node in self.nodes.values():
                if node.instance == key:
                    peer = node
                    break
        run = getattr(peer, "_run_turn", None) if peer is not None else None
        if not callable(run):
            raise AgentCommError(f"no handler for {key!r}")
        return run(peer.name, text, correlation_id, caller_call_id, context_id)


class LocalGroupAgentComm(LocalLinkBase, ChainMember, AgentCommContract, Stateful):
    """L7 local-group link: unicast, seedable anycast, moderator channels.

    Pass a shared ``LocalGroupFabric`` from Python, or put ``local-group`` at
    the bottom of a stack: the stack creates one fabric (``shared_service``)
    and hands it to every agent, named ``<identity>/<agent_id>``. ``stop`` unregisters this
    link, removes channels it moderated, and rejects later
    sends. Unicast with no handler raises. Group posts go to the recipient
    inbox host. Capabilities do not claim ``reliable``.
    """

    CAPABILITIES: ClassVar[dict[str, bool]] = capability_set(
        unicast=True, anycast=True, group=True, ordered=True, isolation=True, carries=True, negotiate=True
    )
    USES: ClassVar[frozenset[str]] = LINK_USES
    _FABRIC_PARAMS: ClassVar[tuple[str, ...]] = (
        "history_limit",
        "overflow",
        "max_message_size",
        "seed",
        "deterministic",
    )

    @classmethod
    def shared_service(cls, params: Mapping[str, Any]) -> LocalGroupFabric:
        """One fabric for every agent on a stack. A stack passes it back as ``service=``."""
        return LocalGroupFabric(**{key: params[key] for key in cls._FABRIC_PARAMS if key in params})

    @classmethod
    def agent_name(cls, params: Mapping[str, Any], agent_id: str) -> str:
        """An agent's name on a stack: ``<identity>/<agent_id>``, from the row's three-part ``identity``."""
        return instance_name(str(params.get("identity") or ""), agent_id)

    def __init__(
        self,
        run_turn: RunTurnFn | None = None,
        *,
        name: str,
        fabric: LocalGroupFabric | None = None,
        service: LocalGroupFabric | None = None,
        on_request: OnRequestFn | None = None,
        seed: int | None = 0,
        history_limit: int = 4096,
        overflow: str = "reject",
        max_message_size: int = MAX_MESSAGE_SIZE,
        deterministic: bool = True,
        reply_timeout_s: float | None = None,
        control: ControlContract | None = None,
        session_id: str = "",
        host: InboxHost | None = None,
        steer_peers: Mapping[str, str] | Sequence[str] | None = None,
    ) -> None:
        parts = require_instance_name(name)
        self.name = "/".join(parts)
        self.namespace = namespace_of(parts)
        self.service = "/".join(parts[:3])
        self.instance = parts[3]
        super().__init__(agent_id=self.name, control=control, steer_peers=steer_peers)
        self._run_turn = None if on_request is not None else run_turn
        self._on_request = on_request
        if fabric is None:
            fabric = service
        if fabric is None:
            self.fabric = LocalGroupFabric(
                seed=seed,
                history_limit=history_limit,
                overflow=overflow,
                max_message_size=max_message_size,
                deterministic=deterministic,
            )
        elif isinstance(fabric, LocalGroupFabric):
            self.fabric = fabric
        else:
            raise AgentCommError("local-group fabric must be a LocalGroupFabric; the session injects it")
        self._host = host
        self._receiver: Receiver | None = None
        if host is not None and self.fabric.host is None:
            self.fabric.host = host
        self._subscribers: list[Callable[[Envelope], None]] = []
        self._sticky: dict[str, str] = {}
        self._started = False
        self._stopped = False
        self._taken: OrderedDict[tuple[str, str, str], concurrent.futures.Future[str]] = OrderedDict()
        self._taken_lock = threading.Lock()
        self.reply_timeout_s = None if reply_timeout_s is None else float(reply_timeout_s)
        self.session_id = str(session_id or "").strip()
        self.state = LinkState(link=self)
        self.fabric.register(self)

    @property
    def session(self) -> str:
        """The MAS session this link was built for. Same value as ``session_id``."""
        return self.session_id

    def declare_state(self, registry: Any, *, agent_id: str = "") -> None:
        """Keep this link's channels in the session's checkpoints (one map per link, named by the link)."""
        self.declare_into(
            registry,
            name=plugin_map_name("local-group", agent_id=agent_id, instance=self.name),
            owner=f"LocalGroupAgentComm({self.name})",
            kind="agent_comm",
        )

    def _resolved_steer_peers(self) -> set[str]:
        names: set[str] = set()
        for raw in self._steer_sessions:
            try:
                names.add(self._resolve(raw).name)
            except AgentCommError:
                continue
        return names

    def _steer(self, peer: LocalGroupAgentComm, text: str, *, mode: str) -> str:
        return dispatch_steer(
            self._control,
            session_id=peer.session_id,
            text=text,
            mode=mode,
            target=peer.name,
            allowed=self._resolved_steer_peers(),
            sender=self.agent_id,
        )

    def bind(self, lower: object) -> None:
        del lower

    def start(self) -> None:
        if self._stopped:
            raise AgentCommError(f"{self.name} is stopped")
        if self._started:
            return
        self._started = True

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.fabric.unregister(self)
        self._subscribers.clear()

    def _require_live(self) -> None:
        if self._stopped:
            raise AgentCommError(f"{self.name} is stopped")

    async def asend(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
    ) -> str:
        steered = self._steer_if_requested(target_agent_id, task, headers=headers, context=context)
        if steered is not None:
            return steered
        peer, envelope = self._prepare_send(
            target_agent_id,
            task,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
            headers=headers,
            context=context,
        )
        try:
            result = await asyncio.wait_for(peer._areceive_request(envelope), timeout=self.reply_timeout_s)
        except TimeoutError:
            raise AgentCommError("reply timed out") from None
        return send_result(str(envelope["intent"]), result)

    def _steer_if_requested(
        self,
        target_agent_id: str,
        task: str,
        *,
        headers: dict[str, str] | None,
        context: SendContext | None,
    ) -> str | None:
        _headers, aligned = align_send(headers, context, sender=self.agent_id, session=self.session_id)
        del _headers
        if normalize_send_intent(aligned.intent) != STEER_INTENT:
            return None
        self._require_live()
        self._check_size(task)
        require_honoured_intent(self, STEER_INTENT)
        peer = self._resolve(target_agent_id)
        return self._steer(peer, task, mode=aligned.mode)

    def _prepare_send(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int,
        caller_call_id: str,
        context_id: str,
        headers: dict[str, str] | None,
        context: SendContext | None,
    ) -> tuple[LocalGroupAgentComm, dict[str, Any]]:
        self._require_live()
        self._check_size(task)
        headers, context = align_send(headers, context, sender=self.agent_id, session=self.session_id)
        kind = require_honoured_intent(self, context.intent)
        peer = self._resolve(target_agent_id)
        context_id = outgoing_context(context_id, context.sender, peer.name, kind)
        payload = inbound_payload(task, sender=context.sender, intent=kind)
        env, _ignored = message_envelope(
            sender=context.sender,
            recipient=peer.name,
            body=payload,
            session=context.session,
            intent=kind,
            headers=merge_headers(headers),
            fields=context.fields,
            message_id=context.message_id,
            carried=context.carried,
        )
        envelope = {
            "sender": env.sender,
            "task": payload,
            "intent": kind,
            "headers": dict(env.headers),
            "correlation_id": correlation_id,
            "caller_call_id": caller_call_id,
            "context_id": context_id,
            "session": env.session,
            "fields": dict(env.fields),
            "id": env.id,
            "sent_at": env.sent_at,
            "recipient": env.recipient,
        }
        if env.carried:  # opt-in: nothing is added to a message that carries no state
            envelope["carried"] = dict(env.carried)
        return peer, envelope

    def _handler_kwargs(self, envelope: dict[str, Any]) -> dict[str, Any]:
        return {
            "sender": envelope["sender"],
            "intent": str(envelope.get("intent") or ""),
            "agent_id": self.agent_id,
            "correlation_id": envelope.get("correlation_id", 0),
            "caller_call_id": envelope.get("caller_call_id", ""),
            "context_id": envelope.get("context_id", ""),
        }

    def _inbound(self, envelope: dict[str, Any] | Envelope):
        if isinstance(envelope, Envelope):
            return bound_envelope(envelope)
        return bound_envelope(
            message_envelope(
                sender=str(envelope.get("sender") or ""),
                recipient=str(envelope.get("recipient") or self.name),
                body=str(envelope.get("task") or envelope.get("body") or ""),
                session=str(envelope.get("session") or ""),
                intent=str(envelope.get("intent") or ""),
                headers=envelope.get("headers") or {},
                fields=envelope.get("fields") or {},
                carried=envelope.get("carried") or {},
                message_id=str(envelope.get("id") or ""),
                sent_at=float(envelope["sent_at"]) if envelope.get("sent_at") is not None else None,
            )[0]
        )

    async def _once(self, key: tuple[str, str, str], run: Callable[[], Awaitable[str]]) -> str:
        """Run ``run`` for a message id not taken yet; a resend of the id gets the first answer, not a new turn.

        A run that failed is forgotten, so a retry runs. A first run that is cancelled is forgotten too, and the
        resends that were waiting for it do not inherit the cancellation: one of them takes over and runs.
        The table keeps the replies of the last ``SEEN_LIMIT`` ids in memory, whatever their size."""
        while True:
            with self._taken_lock:
                prior = self._taken.get(key)
                if prior is None:
                    mine: concurrent.futures.Future[str] = concurrent.futures.Future()
                    self._taken[key] = mine
                    while len(self._taken) > SEEN_LIMIT:
                        self._taken.popitem(last=False)
            if prior is None:
                break
            try:
                # shielded: a waiter that is cancelled must not cancel the run the others wait for
                return await asyncio.shield(asyncio.wrap_future(prior))
            except asyncio.CancelledError:
                if not prior.cancelled():
                    raise  # this waiter itself was cancelled
                # the first run was cancelled: look again, and run it here if no one else has
        try:
            result = await run()
        except BaseException as exc:
            with self._taken_lock:
                if self._taken.get(key) is mine:
                    self._taken.pop(key, None)
            if isinstance(exc, asyncio.CancelledError):
                mine.cancel()
            else:
                mine.set_exception(exc)
            raise
        mine.set_result(result)
        return result

    async def _areceive_request(self, envelope: dict[str, Any]) -> str:
        self._require_live()
        with self._inbound(envelope), bound_headers(envelope.get("headers")):
            if self._on_request is not None:
                handle = self._on_request

                async def run() -> str:
                    return await acall(handle, str(envelope["task"]), **self._handler_kwargs(envelope))

                mid = str(envelope.get("id") or "")
                if not mid:
                    return await run()
                return await self._once(
                    (str(envelope.get("session") or ""), str(envelope.get("sender") or ""), mid), run
                )
            host = self._inbox_host()
            if host is not None:
                env, _ignored = message_envelope(
                    sender=self._inbox_id(str(envelope.get("sender") or "")),
                    recipient=self.instance,
                    body=str(envelope.get("task") or envelope.get("body") or ""),
                    session=str(envelope.get("session") or self.session_id or ""),
                    intent=str(envelope.get("intent") or "task"),
                    headers=envelope.get("headers") or {},
                    fields=envelope.get("fields") or {},
                    carried=envelope.get("carried") or {},
                    message_id=str(envelope.get("id") or ""),
                    sent_at=float(envelope["sent_at"]) if envelope.get("sent_at") is not None else None,
                )
                return await host.aput(
                    env,
                    correlation_id=int(envelope.get("correlation_id") or 0),
                    caller_call_id=str(envelope.get("caller_call_id") or ""),
                    context_id=str(envelope.get("context_id") or ""),
                )
        raise AgentCommError(f"no handler for {self.name}")

    def member_channels(self) -> list[str]:
        """Names of the channels this link is a member of."""
        return sorted(
            state.name for state in self.fabric.channels.values() if self.name in state.members and not state.closed
        )

    def create_channel(self, name: str, members: list[str], options: dict[str, Any] | None = None) -> str:
        self._require_live()
        if options:
            raise AgentCommError("create_channel options are not supported")
        key = self._channel_key(name, creating=True)
        existing = self.fabric.channels.get(key)
        if existing is not None and not existing.closed:
            if existing.moderator == self.name:
                return existing.name
            raise AgentCommError(f"channel {name!r} already exists")
        resolved = {self._member_key(member) for member in members}
        resolved.add(self.name)
        self.fabric.channels[key] = _Channel(
            name=name,
            key=key,
            namespace=self.namespace,
            members=resolved,
            moderator=self.name,
        )
        return name

    def invite(self, channel: str, member: str) -> None:
        self._require_live()
        state = self._require_moderator(channel)
        state.members.add(self._member_key(member))

    def remove(self, channel: str, member: str) -> None:
        self._require_live()
        state = self._require_moderator(channel)
        state.members.discard(self._member_key(member))

    def close_channel(self, channel: str) -> None:
        self._require_live()
        self._require_moderator(channel).closed = True

    def members(self, channel: str) -> list[str]:
        self._require_live()
        return sorted(self._channel(channel).members)

    def publish(
        self,
        channel: str,
        payload: str,
        *,
        to: str | None = None,
        headers: dict[str, str] | None = None,
        context: SendContext | None = None,
        fields: dict[str, str] | None = None,
    ) -> dict[str, str]:
        self._require_live()
        self._check_size(payload)
        state = self._channel(channel)
        if state.closed:
            raise AgentCommError(f"channel {channel!r} is closed")
        if self.name not in state.members:
            raise AgentCommError(f"{self.name!r} is not a member of {channel!r}")
        headers, context = align_send(headers, context, sender=self.agent_id, session=self.session_id)
        labelled = inbound_payload(payload, sender=context.sender, intent=PUBLISH_INTENT)
        targets = self._publish_targets(state, to)
        recipient = targets[0].name if to is not None and targets else ""
        env, _ignored = message_envelope(
            sender=context.sender,
            recipient=recipient,
            body=labelled,
            session=context.session,
            intent=PUBLISH_INTENT,
            channel=channel,
            headers=merge_headers(headers),
            fields={**context.fields, **dict(fields or {})},
            message_id=context.message_id or self.fabric.next_id(),
        )
        self._assert_history_room(state)
        queued = [peer for peer in targets if not peer._subscribers]
        for peer in queued:
            peer._assert_host_room(env.session or peer.session_id)
        state.history.append(env)
        refused: list[str] = []
        for peer in targets:
            item = replace(env, recipient=peer.name)
            if peer._subscribers:
                peer._notify(item)
                continue
            host = peer._inbox_host()
            if host is None:
                continue
            try:
                host.put(replace(item, sender=self.instance, recipient=peer.instance))
            except AgentCommError as exc:  # one member refusing must not hide the message from the others
                refused.append(f"{peer.instance}: {exc}")
        if refused:
            raise AgentCommError(f"channel {channel!r}: delivered to the others; refused by " + "; ".join(refused))
        return {"channel": channel, "sender": self.agent_id, "id": env.id}

    def subscribe(self, callback: Callable[[Envelope], None]) -> None:
        self._require_live()
        self._subscribers.append(callback)

    def _publish_targets(self, state: _Channel, to: str | None) -> list[LocalGroupAgentComm]:
        if to is not None:
            key = self._member_key(to)
            if key not in state.members:
                raise AgentCommError(f"{to!r} is not a member of {state.name!r}")
            peer = self.fabric.nodes.get(key)
            if peer is None or peer is self:
                raise AgentCommError(f"no peer {to!r}")
            return [peer]
        targets: list[LocalGroupAgentComm] = []
        for key in state.members:
            if key == self.name:
                continue
            peer = self.fabric.nodes.get(key)
            if peer is not None:
                targets.append(peer)
        return targets

    def _assert_history_room(self, state: _Channel) -> None:
        if len(state.history) < self.fabric.history_limit:
            return
        if self.fabric.overflow == "drop_oldest" and state.history:
            state.history.pop(0)
            return
        raise AgentCommError("history overflow")

    def _inbox_id(self, name: str) -> str:
        """The MAS agent id the inbox keys on: the instance, not the four-part link name."""
        key = str(name or "").strip()
        peer = self.fabric.nodes.get(key)
        if peer is not None:
            return peer.instance
        parts = parse_name(key) if key else ()
        if len(parts) == 4:
            return parts[3]
        if len(parts) == 1:
            return parts[0]
        return self.instance

    def bind_receiver(self, receiver: Receiver) -> None:
        """The receiving half of carried state for a link that has no inbox host (a handler takes the message)."""
        self._receiver = receiver

    async def anegotiate(self, target_agent_id: str, sender: str, offer: Offer) -> Profile:
        """Carried state, negotiation: the peer's receiver (its own, or its inbox host's) answers the offer."""
        peer = self._resolve(target_agent_id)
        receiver = peer._receiver
        if receiver is not None:
            return receiver.accept_offer(sender, offer)
        host = peer._inbox_host()
        if host is None:
            raise CarriedRefusal(UNSUPPORTED, f"{target_agent_id} takes no carried state")
        return host.accept_offer(peer.instance, sender, offer)

    def _inbox_host(self) -> Any:
        """The fabric's inbox. A forgotten ``host=`` on one peer still shares it."""
        host = self._host or self.fabric.host
        if host is None:
            if self._run_turn is None:
                return None
            host = ensure_receive_host(None, self.fabric.dispatch_turn)
        self._host = host
        if self.fabric.host is None:
            self.fabric.host = host
        bind_host_loop(host)
        return host

    def _assert_host_room(self, session: str) -> None:
        host = self._host or self.fabric.host
        if host is None:
            return
        plugin = host.plugin_for(self.instance)
        overflow = str(getattr(plugin, "overflow", "reject") or "reject")
        if overflow != "reject":
            return
        limit = int(getattr(plugin, "limit", 64) or 64)
        if host.view(self.instance, session).depth >= limit:
            raise AgentCommError("inbox overflow")

    def _notify(self, envelope: Envelope) -> None:
        with self._inbound(envelope), bound_headers(envelope.headers):
            for callback in list(self._subscribers):
                try:
                    callback(envelope)
                except Exception:
                    _log.exception("local-group subscriber failed for %s", self.name)

    def _check_size(self, payload: str) -> None:
        check_message_size(payload, max_size=self.fabric.max_message_size)

    def _channel_key(self, channel: str, *, creating: bool = False) -> str:
        parts = parse_name(channel)
        if len(parts) == 1:
            key = f"{self.namespace}/{parts[0]}"
        else:
            if namespace_of(parts) != self.namespace:
                raise AgentCommError(f"channel {channel!r} is isolated from {self.namespace}")
            key = "/".join(parts)
        if creating:
            self._reject_shadow(channel, key)
        return key

    def _reject_shadow(self, channel: str, key: str) -> None:
        if key in self.fabric.nodes:
            raise AgentCommError(f"channel {channel!r} shadows an agent")
        short = parse_name(channel)
        if len(short) == 1:
            for node in self.fabric.nodes.values():
                if node.namespace == self.namespace and node.instance == short[0]:
                    raise AgentCommError(f"channel {channel!r} shadows an agent")
        if len(short) == 3:
            for node in self.fabric.nodes.values():
                if node.service == key:
                    raise AgentCommError(f"channel {channel!r} shadows a service")
        if len(short) == 4:
            raise AgentCommError(f"channel {channel!r} shadows an agent name")

    def _channel(self, channel: str) -> _Channel:
        state = self.fabric.channels.get(self._channel_key(channel))
        if state is None:
            raise AgentCommError(f"unknown channel {channel!r}")
        if state.namespace != self.namespace:
            raise AgentCommError(f"channel {channel!r} is isolated from {self.namespace}")
        return state

    def _require_moderator(self, channel: str) -> _Channel:
        state = self._channel(channel)
        if state.moderator != self.name:
            raise AgentCommError("only the moderator may change membership")
        return state

    def _member_key(self, member: str) -> str:
        parts = parse_name(member)
        if len(parts) == 1:
            matches = [
                node.name
                for node in self.fabric.nodes.values()
                if node.namespace == self.namespace and node.instance == parts[0]
            ]
            if len(matches) > 1:
                raise AgentCommError(f"ambiguous short name {member!r}")
            if len(matches) == 1:
                return matches[0]
            return f"{self.service}/{parts[0]}"
        if len(parts) == 4:
            if namespace_of(parts) != self.namespace:
                raise AgentCommError(f"cross-namespace member {member!r} is isolated")
            return "/".join(parts)
        raise AgentCommError(f"unsupported name {member!r}")

    def _resolve(self, target: str) -> LocalGroupAgentComm:
        parts = parse_name(target)
        if len(parts) == 1:
            matches = [
                node
                for node in self.fabric.nodes.values()
                if node.namespace == self.namespace and node.instance == parts[0]
            ]
        elif len(parts) == 3:
            prefix = "/".join(parts)
            if namespace_of(parts) != self.namespace:
                raise AgentCommError(f"anycast target {target!r} is isolated")
            bound = self._sticky.get(prefix)
            if bound is not None:
                sticky = self.fabric.nodes.get(bound)
                if sticky is not None:
                    return sticky
            matches = [node for node in self.fabric.nodes.values() if node.name.startswith(prefix + "/")]
            if not matches:
                raise AgentCommError(f"no peer {target!r}")
            chosen = self.fabric.pick([node.name for node in matches])
            self._sticky[prefix] = chosen
            return self.fabric.nodes[chosen]
        elif len(parts) == 4:
            full = "/".join(parts)
            if namespace_of(parts) != self.namespace:
                raise AgentCommError(f"unicast target {target!r} is isolated")
            node = self.fabric.nodes.get(full)
            matches = [node] if node is not None else []
        else:
            raise AgentCommError(f"unsupported name {target!r}")
        if not matches:
            raise AgentCommError(f"no peer {target!r}")
        if len(matches) > 1:
            raise AgentCommError(f"ambiguous short name {target!r}")
        return matches[0]
