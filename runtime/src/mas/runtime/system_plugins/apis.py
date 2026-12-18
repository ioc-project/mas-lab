#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The host's doors for the APIs a system plugin may declare (``mas.runtime.boundary.apis``).

A system plugin never walks from the turn context to the inbox of its agent. It calls ``context.apis.timers.arm(...)``:
the door below finds the inbox, sends the machine the input and answers with a plain word. A plugin that did not
declare ``timers`` has refusers in its place (see :func:`system_plugin_api`)."""

from __future__ import annotations

from typing import Any

from mas.runtime.boundary.apis import Api, build_api, declared_uses

ARMED, REPLACED_OR_NEW, NO_INBOX, NO_WAKE = "armed", "armed", "no_inbox", "no_wake"
CANCELLED, NONE_ARMED = "cancelled", "none"


def _inbox(ctx: Any, agent_id: str) -> Any:
    inbox = getattr(getattr(ctx, "agent_comm", None), "inbox", None)
    return inbox(agent_id) if callable(inbox) else None


def arm(ctx: Any, agent_id: str, session_id: str, ident: str, after_s: float) -> str:
    """Arm (or replace) the timer ``ident``: ``armed``, ``no_inbox`` (the agent has none) or ``no_wake`` (its receive
    API starts no turn on a message, so a timer could not be received)."""
    host = _inbox(ctx, agent_id)
    if host is None:
        return NO_INBOX
    return ARMED if host.set_timer(agent_id, session_id, ident, after_s) else NO_WAKE


def cancel(ctx: Any, agent_id: str, session_id: str, ident: str) -> str:
    """Cancel the timer ``ident``: ``cancelled``, ``none`` (no such timer) or ``no_inbox``."""
    host = _inbox(ctx, agent_id)
    if host is None:
        return NO_INBOX
    return CANCELLED if host.cancel_timer(agent_id, session_id, ident) else NONE_ARMED


def listing(ctx: Any, agent_id: str, session_id: str) -> Any:
    """The timers armed for this agent and session, or ``None`` when the agent has no inbox."""
    host = _inbox(ctx, agent_id)
    return None if host is None else host.timers_of(agent_id, session_id)


DOORS = {"timers.arm": arm, "timers.cancel": cancel, "timers.list": listing}


def system_plugin_api(plugin: Any, ids: dict[str, Any]) -> Api:
    """The API of a bound system plugin: what its class declares (``USES``), wired once; ``ids`` rides on events."""
    cls = type(plugin)
    return build_api(
        "system_plugin",
        getattr(plugin, "name", "") or cls.__name__,
        declared_uses(cls, "system_plugin"),
        DOORS,
        context=ids,
    )
