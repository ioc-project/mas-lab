#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The session's ``agent_comm`` chain: start it, link each agent on it, close it."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextvars import ContextVar, Token
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.executor.contexts import ContextPool
from mas.ctl.infra.identities import (
    agent_chains,
    chain_attachments,
    chain_for,
    chain_name,
    has_chain,
    input_chain_for,
)
from mas.ctl.session.turn_guard import TurnGuard
from mas.ctl.session.user_mailbox import UserMailbox
from mas.library.standard.lib.comm.headers import merge_headers
from mas.library.standard.lib.comm.message import message_envelope
from mas.library.standard.lib.comm.receive_host import trace_of
from mas.library.standard.lib.stack import StackHandle
from mas.library.standard.lib.stack.handle import RunTurnFn
from mas.runtime.contracts.agent_comm import AgentCommError, current_session, inbound_send
from mas.runtime.registry.agent_comm_routes import AgentCommRoute

logger = logging.getLogger(__name__)

_drain_timeout: ContextVar[float | None] = ContextVar("mas_drain_timeout", default=None)


def bind_drain_timeout(seconds: float | None) -> Token:
    """The run's wait for its inboxes to empty (and for a busy agent's turn), for the sessions opened from here on.

    Set by whoever starts the run: ``mas-ctl run-mas`` from ``mas_ctl.drain_timeout``, the lab from
    ``executor.drain_timeout`` (else ``executor.timeout``). ``None``: no limit.
    """
    return _drain_timeout.set(None if seconds is None else float(seconds))


def reset_drain_timeout(token: Token) -> None:
    _drain_timeout.reset(token)


class ChainStartError(RuntimeError):
    """The Flavour's chain could not start: a missing secret, an unreachable node, a bad layer param."""


class ChainHandles(Mapping[str, StackHandle]):
    """The chain handles one session opened, by chain name: one ``StackHandle`` per distinct chain.

    Every session owns one from the start, empty until a chain opens. ``close`` closes every
    handle and empties it: it is safe to call twice, and does nothing when no chain was opened.
    A handle that fails to close is logged and the others still close, so ``close`` can run
    in cleanup without hiding the error that ended the session.

    It also keeps one turn lock per agent (``turn_lock``) for chat and tui: a
    user's own turn holds it so a request over a chain waits. Peer delivery
    itself goes through the inbox host, not this lock. ``held`` lists the turns of the
    session that wait for a human, by agent.
    """

    def __init__(self, turn_wait_s: float | None = None) -> None:
        self._handles: dict[str, StackHandle] = {}
        self._turn_locks: dict[str, TurnGuard] = {}
        self._turn_locks_guard = threading.Lock()
        bound = _drain_timeout.get() if turn_wait_s is None else turn_wait_s
        self.turn_wait_s = None if bound is None else float(bound)  # None: no limit
        self.hosts: dict[str, Any] = {}
        self.contexts = ContextPool()  # the instances of the run by (agent, context id)
        self.run_turn: Any = None
        self.session_id: str = ""
        self.mailbox = UserMailbox()
        self.ingress: dict[str, str] = {}  # request trace -> the user address of the endpoint it came in by
        # agent -> (its controller, its inbox, the turn result) of a turn waiting for a human: the operator answers it
        self.held: dict[str, tuple[Any, Any, Any]] = {}
        # delegated turns of the run that ended well / badly: a run in which every delegation failed is not a success
        # (sends may run on several threads, so they count through ``count_delegation``)
        self.delegations_ok = 0
        self.delegations_failed = 0
        self._delegations_guard = threading.Lock()

    def count_delegation(self, ok: bool) -> None:
        with self._delegations_guard:
            if ok:
                self.delegations_ok += 1
            else:
                self.delegations_failed += 1

    def answer(self, to: str, sender: str, text: str, *, failed: bool = False, failure_class: str = "") -> None:
        """The user mailbox: what an agent said to a user (``user`` or ``user:<id>``) from any turn. A plain ``user``
        is the user of the request the turn belongs to: the endpoint that request came in by."""
        if to == "user":
            to = self.ingress.get(trace_of(merge_headers(None).get("traceparent")), to)
        self.mailbox.say(to, sender, text, failed=failed, failure_class=failure_class)

    @property
    def answers(self) -> list[tuple[str, str, str]]:
        return self.mailbox.answers

    def turn_lock(self, agent_id: str) -> TurnGuard:
        """The guard every turn of ``agent_id`` in this session holds: the session turn is not reentrant.

        Re-entrant along one call chain, so a turn that comes back to its own agent (an in-process call)
        still runs as before; any other turn waits up to ``turn_wait_s``, then the request fails.
        """
        with self._turn_locks_guard:
            return self._turn_locks.setdefault(str(agent_id), TurnGuard(str(agent_id), self.turn_wait_s))

    def inbox_host(self, agent_id: str, run_turn: RunTurnFn, session: str = "") -> Any:
        """The inbox of ``agent_id``, made on first use. Each agent owns its own; a sender reaches it by its link."""
        key = str(agent_id)
        with self._turn_locks_guard:
            host = self.hosts.get(key)
            if host is not None:
                return host
            from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
            from mas.library.standard.lib.comm.receive_host import ReceiveHost

            name = str(session or self.session_id or "")
            host = ReceiveHost(
                SessionTurnMailbox(),
                open_sessions={name} if name else set(),
                server=not name,
                send=run_turn,
                forward=lambda env, **kw: self.host_of(env.recipient).put(env, **kw),
            )
            host.fallback_session = name
            host.ingress = self.ingress  # one record of where each request came in, for every agent's inbox
            self.hosts[key] = host
            self.session_id = name
            self.run_turn = run_turn
            return host

    def host_of(self, agent_id: str) -> Any:
        """The inbox of ``agent_id`` as the stack links ask for it; none until a session turn is known."""
        if self.run_turn is None:
            return None
        return self.inbox_host(agent_id, self.run_turn, self.session_id)

    def drain(self, timeout_s: float | None = None) -> None:
        """Wait until every async inbox of the session is empty (``inbox``, ``hybrid``); no-op for the rest.

        Raises ``AgentCommError`` when they do not empty in time. The run driver calls this before it closes.
        A turn of one agent may fill another's inbox, so the pass repeats until none was busy. A ring of agents
        takes as many passes as it has turns: the wait is a time (``turn_wait_s``), not a count of passes.
        Each inbox may use what is left of it, so one slow turn does not fail the run while time remains.
        """
        limits = [t for t in (self.turn_wait_s, timeout_s) if t is not None]
        deadline = time.monotonic() + min(limits) if limits else None  # None: no limit
        while True:
            hosts = list(self.hosts.values())
            for host in hosts:  # an idle host still says whether a turn of it failed and nobody recovered
                waiter = getattr(host, "wait_quiet", None)
                if callable(waiter):
                    waiter(None if deadline is None else max(0.0, deadline - time.monotonic()))
            # a turn of a host waited for may have filled one already waited for: look at all of them again
            if all(getattr(host, "async_idle", lambda: True)() for host in hosts):
                return
            if deadline is not None and time.monotonic() > deadline:
                raise AgentCommError("inbox did not drain")

    def __getitem__(self, name: str) -> StackHandle:
        return self._handles[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._handles)

    def __len__(self) -> int:
        return len(self._handles)

    def add(self, name: str, handle: StackHandle) -> None:
        self._handles[name] = handle

    def close(self) -> None:
        self.contexts.close()
        handles = list(self._handles.items())
        self._handles.clear()
        hosts = list(self.hosts.values())
        self.hosts.clear()
        for host in hosts:
            closer = getattr(host, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    logger.exception("failed to close inbox host")
        for name, handle in handles:
            try:
                handle.close()
            except Exception:
                logger.exception("failed to close stack %s", name)


#: The field a turn's message carries when it came in on an agent's input chain: a user turn, not a peer send.
INPUT_FIELD = "x.mas.input"


def inbox_turn(host: Any, run_turn: RunTurnFn, *, user_input: bool = False) -> RunTurnFn:
    """Inbound chain requests enter the inbox. The host starts the turn.

    With ``user_input`` the request came in on the agent's input chain: its message keeps the sender the layers
    below named (none when they named none) and carries ``x.mas.input: user``. On any other path the field is
    dropped, so a remote peer cannot send it. The label is for plugins and traces to read: nothing in the runtime
    acts on it yet.
    """

    async def turn(
        agent_id: str,
        task: str,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> str:
        rec = inbound_send()
        session = str(
            (rec.session if rec else "") or current_session() or getattr(host, "fallback_session", "") or "session"
        )
        fields = {key: value for key, value in ((rec.fields if rec else None) or {}).items() if key != INPUT_FIELD}
        if user_input:
            fields[INPUT_FIELD] = "user"
        env, _ignored = message_envelope(
            sender=rec.sender if rec else "",
            recipient=str(agent_id),
            body=str(task),
            session=session,
            intent=(rec.intent if rec else "") or "task",
            channel=rec.channel if rec else "",
            fields=fields,
            message_id=rec.id if rec else "",
        )
        return await host.aput(
            env,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            context_id=context_id,
        )

    return turn


def _copy_chain(chain: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy layer rows so a start cannot mutate the Flavour chain. SecretRef objects stay refs."""
    out: list[dict[str, Any]] = []
    for layer in chain:
        params = dict(layer.get("params") or {})
        out.append({"type": layer.get("type"), "params": params})
    return out


def chain_handle(
    registry: Any, chain: list[dict[str, Any]], *, handles: ChainHandles, where: str = "bind.agent_comm"
) -> StackHandle | None:
    """The started handle of one chain, kept in the session's ``handles``; one handle per distinct chain.

    The handle has no turn of its own: only an agent served on the chain is linked with one.
    A chain that cannot start closes every handle the session already opened; ``where`` names the Flavour key
    of the chain in the error.
    """
    if not chain:
        return None
    name = chain_name(chain)
    if name in handles:
        return handles[name]
    try:
        handle = StackHandle(
            name,
            _copy_chain(list(chain)),
            registry=registry,
            inbox_of=handles.host_of,
            session_id=handles.session_id,
        )
        handle.start()
    except ChainStartError:
        handles.close()
        raise
    except Exception as exc:
        handles.close()
        raise ChainStartError(f"{where} {name!r}: {exc}") from exc
    handles.add(name, handle)
    return handle


def _link(
    handle: StackHandle,
    caller: str,
    chain: list[dict[str, Any]],
    *,
    run_turn: RunTurnFn | None,
    handles: ChainHandles,
    where: str,
) -> Any:
    """``caller``'s link on a started chain; a link that cannot connect closes the session's chains."""
    try:
        return handle.link(caller, run_turn=run_turn)
    except Exception as exc:  # the link connects here: an unreachable node, a bad layer param
        handles.close()
        raise ChainStartError(f"{where} {chain_name(chain)!r}: agent {caller!r}: {exc}") from exc


def chain_links(
    registry: Any,
    resolved: ResolvedInfra,
    *,
    run_turn: RunTurnFn,
    local_ids: list[str],
    handles: ChainHandles,
    peers: dict[str, set[str]],
    registries: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, AgentCommRoute]]]:
    """Each local agent's links on the Flavour's chains, and the chain routes each sender has.

    An agent served here (``listen``) gets a link on its own chain and is
    reached on it: requests that arrive go through the session inbox
    (``ReceiveHost.put``). A sender gets a link on the chain of each
    target it delegates to that is reached over a chain (``connect``), and
    routes that target through it; that link has no turn, so a request that
    reaches it is refused. An agent that neither serves nor sends keeps the
    default in-process link. ``registries`` maps an agent id to its session's state registry: the links of that agent
    declare the state they keep into it, so its checkpoints hold their channels.
    """
    if not has_chain(resolved):
        return {}, {}
    served, used = chain_attachments(resolved)
    handlers: dict[str, Any] = {}
    routes_for: dict[str, dict[str, AgentCommRoute]] = {}
    for caller in local_ids:
        routes: dict[str, AgentCommRoute] = {}
        for chain in agent_chains(caller, peers=peers, infra=resolved):
            handle = chain_handle(registry, chain, handles=handles)
            own = caller in served and chain_name(chain) == chain_name(chain_for(resolved, caller))
            serve_turn = inbox_turn(handles.inbox_host(caller, run_turn), run_turn)
            comm = _link(
                handle, caller, chain, run_turn=serve_turn if own else None, handles=handles, where="bind.agent_comm"
            )
            session_state = (registries or {}).get(caller)
            if session_state is not None:
                comm.declare_state(session_state, agent_id=caller)
            if own:
                handlers[caller] = comm
                routes[caller] = AgentCommRoute(caller, handle.plugin_id, comm)
            handlers.setdefault(caller, comm)
            for target in sorted((peers.get(caller) or set()) & used):
                if chain_name(chain_for(resolved, target)) == chain_name(chain):
                    routes[target] = AgentCommRoute(target, handle.plugin_id, comm)
        input_chain = input_chain_for(resolved, caller)
        if input_chain:  # user input: the agent is hosted on this chain, and no peer is routed through it
            where = f"bind.agents.{caller}.input"
            handle = chain_handle(registry, input_chain, handles=handles, where=where)
            serve_turn = inbox_turn(handles.inbox_host(caller, run_turn), run_turn, user_input=True)
            _link(handle, caller, input_chain, run_turn=serve_turn, handles=handles, where=where)
        if routes:
            routes_for[caller] = routes
    return handlers, routes_for
