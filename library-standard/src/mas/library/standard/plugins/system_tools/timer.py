#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""System plugin ``timer``: an event source. ``timer_set`` arms a timer, ``timer_cancel`` drops it.

When a timer is due, the agent's inbox puts a message from the agent to itself, whose text is the timer's id. It is an
external event like any message: it waits behind the running turn, and a design pattern or the model reads it and
decides (act, ignore, arm another). Several timers per agent; the due times are in the inbox checkpoint.

The plugin is never on by default. A design pattern whose card says ``needs: {system_plugin: [timer]}`` calls the
tools as ordinary tool calls; an agent lists ``timer`` in ``spec.system_plugins`` to give the same tools to its model.
Settings: ``max_timers`` (armed at once, per agent) and ``max_after_s`` (longest delay); neither is set by default.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mas.runtime.registry.provider_protocol import ManifestToolLoadError
from mas.runtime.system_plugins import (
    CallContext,
    SessionContext,
    SystemPluginBase,
    ToolDefinition,
    UnknownSystemToolError,
)

MAX_ID = 256
_NO_INBOX = "[timer] this agent has no inbox, so it cannot receive a timer"
_ID = {"type": "string", "minLength": 1, "maxLength": MAX_ID}

DEFINITIONS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        name="timer_set",
        description=(
            "Arm a timer. After `after_s` seconds you get a message from yourself whose text is `id`, unless you "
            "cancel it first. Arming an id that is already armed replaces it."
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {"id": _ID, "after_s": {"type": "number", "minimum": 0}},
            "required": ["id", "after_s"],
        },
        is_read_only=False,
        is_destructive=False,
        is_idempotent=True,
        is_open_world=False,
    ),
    ToolDefinition(
        name="timer_cancel",
        description="Cancel an armed timer by its id.",
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {"id": _ID},
            "required": ["id"],
        },
        is_read_only=False,
        is_destructive=False,
        is_idempotent=True,
        is_open_world=False,
    ),
)


@dataclass
class _State:
    agent_id: str
    session_id: str


class TimerPlugin(SystemPluginBase):
    """Timers of this session's agent. Settings: ``max_timers``, ``max_after_s``."""

    name = "timer"
    USES = frozenset({"timers"})
    #: The settings the plugin takes; the kit holds it to the limits only if both ceilings are declared.
    SETTINGS = ("max_timers", "max_after_s")

    def __init__(self, **settings: Any) -> None:
        unknown = set(settings) - set(self.SETTINGS)
        if unknown:
            raise ManifestToolLoadError(f"timer: unknown setting {sorted(unknown)[0]!r}")
        self.max_timers = settings.get("max_timers")
        self.max_after_s = settings.get("max_after_s")
        self._state: _State | None = None

    def tools(self, ctx: Any | None = None) -> Sequence[ToolDefinition]:
        return DEFINITIONS

    def bind(self, session: SessionContext) -> object:
        self._state = _State(session.agent_id, session.session_id)
        return self._state

    def restore(self, snapshot: Mapping[str, Any]) -> object:  # the due times are in the inbox checkpoint
        if self._state is None:
            raise RuntimeError("TimerPlugin.restore called before bind")
        return self._state

    def call(self, tool: str, args: Mapping[str, Any], *, state: object, context: CallContext) -> str:
        if tool not in {d.name for d in DEFINITIONS}:
            raise UnknownSystemToolError(tool)
        st: _State = state  # type: ignore[assignment]
        timers = context.apis.timers
        ident = args.get("id")
        if not isinstance(ident, str) or not ident or len(ident) > MAX_ID or set(args) - {"id", "after_s"}:
            return "[timer] id must be a non-empty string and the only arguments are id and after_s"
        if tool == "timer_cancel":
            done = timers.cancel(context.ctx, st.agent_id, st.session_id, ident)
            return _NO_INBOX if done == "no_inbox" else "cancelled" if done == "cancelled" else "no such timer"
        after = args.get("after_s")
        if isinstance(after, bool) or not isinstance(after, (int, float)) or not math.isfinite(after) or after < 0:
            return "[timer] after_s must be a number of seconds, 0 or more"
        if self.max_after_s is not None and after > self.max_after_s:
            return f"[timer] after_s is over the limit of {self.max_after_s} seconds"
        armed = timers.list(context.ctx, st.agent_id, st.session_id)
        if armed is None:
            return _NO_INBOX
        if self.max_timers is not None and ident not in armed and len(armed) >= self.max_timers:
            return f"[timer] {len(armed)} timers are armed, the limit is {self.max_timers}"
        if timers.arm(context.ctx, st.agent_id, st.session_id, ident, after) != "armed":
            return "[timer] this agent's receive API starts no turn on a message, so it cannot receive a timer"
        return f"armed {ident!r} in {after:g} s"
