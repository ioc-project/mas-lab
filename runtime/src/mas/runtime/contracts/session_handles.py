#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a session lends to the plugins that serve it: its ids, its skills, its control handles.

None of it is conversation. The context host keeps the transcript, the working memory and the archive; the session owns
these handles (it builds them, replaces them when it revises the running spec) and puts them on the host as
``host.handles`` so a layer, a tool or the engine reaches them from the one object they are already given. The host
never reads them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SessionHandles:
    """The session-owned half of what used to be one assembler object."""

    # Ids of the run: the driver sets them when a turn starts.
    session_id: str = ""
    agent_id: str = ""
    correlation_id: int = 0
    # SkillRegistry, SkillSessionState (activation dedup) and the plugin that pins activated bodies, set by the skill
    # catalog plugin; the pin and unload switches come from the skills config.
    skill_registry: Any | None = None
    skill_session_state: Any | None = None
    activated_skills_plugin: Any | None = None
    skill_pin_activated: bool = True
    skill_allow_unload: bool = False
    # Sub-agent spawning and the control tools: switched by the running spec.
    allow_subagent_spawning: bool = False
    subagent_templates: list[dict[str, Any]] = field(default_factory=list)
    allow_control_tools: bool = False
    # ``ControlContract`` narrowed to ``layer_state`` / ``set_layer_state``, for the call layers.
    layer_control: Any | None = None
    # ``(plugin_type, name) -> ControlContract`` that may do only what the plugin declared in the ``effects`` of its
    # library row; set by the session manager.
    plugin_control: Any | None = None
    # The running spec (copied from the agent spec at start, then revised); set by the session manager.
    current_spec: dict[str, Any] | None = None
    on_stream_chunk: Any = None
    # The session registry that the host and the skills declare their maps into. None outside a session.
    state_registry: Any | None = field(default=None, compare=False, repr=False)


def handles_of(ctx: Any) -> SessionHandles | None:
    """The handles on ``ctx``, or None when ``ctx`` is not a host (a sealed tool context, nothing at all).

    A call context is whatever the engine passes down; this is the one place that asks it for its handles.
    """
    handles = getattr(ctx, "handles", None)
    return handles if isinstance(handles, SessionHandles) else None


def ids_of(ctx: Any) -> tuple[str, str]:
    """``(session_id, agent_id)`` of the run ``ctx`` belongs to: the handles' when it is a host, else its own (a sealed
    tool context carries both)."""
    handles = handles_of(ctx)
    source = handles if handles is not None else ctx
    return str(getattr(source, "session_id", "") or ""), str(getattr(source, "agent_id", "") or "")


def current_spec_for_advertise(ctx: Any | None, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """Advertise/execute from the live spec revision when a session has one."""
    if ctx is not None:
        spec_log = getattr(ctx, "spec_log", None)
        session_id = ids_of(ctx)[0] or None
        session = getattr(ctx, "managed_session", None)
        if spec_log is None and session is not None:
            spec_log = getattr(session, "spec_log", None)
            session_id = session_id or getattr(session, "session_id", None)
        if spec_log is not None and session_id:
            current = spec_log.current_spec(str(session_id))
            if current:
                return current
        handles = handles_of(ctx)
        cached = handles.current_spec if handles is not None else None
        if isinstance(cached, dict) and cached:
            return dict(cached)
    return dict(fallback or {})
