#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Skill session state — per-session tracking of activated skills.

Implements agentskills.io Step 5 §Deduplicate activations:

    Consider tracking which skills have been activated in the current
    session.  If the model (or user) attempts to load a skill that's already
    in context, you can skip the re-injection to avoid the same instructions
    appearing multiple times in the conversation.

``SkillSessionState`` is stored on ``ctx.skill_session_state`` and is
populated by ``SkillToolsPlugin.activate_skill()`` the first time a skill is
loaded.  Subsequent calls for the same skill name return a lightweight notice
instead of re-loading the full body.

Context compaction protection
------------------------------
Activated skill content lives as tool results in the conversation's committed
messages.  To protect activated skills from context compaction (sliding-window
eviction or summarisation), the session state exposes the list of activated
skill names so the context manager can consult it.

Concretely, ``SkillCatalogPlugin.collect_context()`` emits a supplementary
``ContextPart.skills()`` for each already-activated skill, pinning a compact
"activation notice" in the ``SYSTEM_SKILLS`` band on every subsequent assembly
pass.  This notice reminds the model that the skill is in context without
repeating the full body, and signals to any eviction strategy that the entry
must survive compaction.
"""

from __future__ import annotations

from dataclasses import dataclass

from mas.runtime.state.fields import PluginState, Stateful, state_field


@dataclass
class ActivatedSkill:
    """Record of a skill that has been loaded during the current session."""

    name: str = ""
    turn: int = 0  # conversation turn index when activated (informational)
    notices: int = 0  # how many times re-activation was attempted (for telemetry)
    # The skill's ``allowed-tools`` list as it was when the skill was activated (empty = the skill names none).
    # The governance plugin ``gov_skill_allowed_tools`` reads it from the session map, so it needs no registry.
    allowed_tools: tuple[str, ...] = ()


@dataclass(eq=False)
class SkillSessionState(PluginState, Stateful):
    """Per-session tracker for activated skills.

    Stored on ``ctx.skill_session_state`` (``AutoCtxAssembler`` field). The session binds it as the map
    ``<agent id>/skills``, so a checkpoint keeps which skills are activated and a load does not inject them again.
    Thread-safety is not required: a single agent session is processed
    sequentially from the kernel's perspective.
    """

    plugin_id = "skills"
    # One tracker per session, compared and hashed by identity (it is a key in registries of live objects)
    __eq__ = object.__eq__
    __hash__ = object.__hash__
    activated: dict[str, ActivatedSkill] = state_field(default_factory=dict)

    @property
    def state(self) -> PluginState:  # type: ignore[override]
        return self

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def mark_activated(self, name: str, turn: int = 0, allowed_tools: tuple[str, ...] = ()) -> ActivatedSkill:
        """Record *name* as activated.  Idempotent — returns existing record on repeat."""
        if name not in self.activated:
            self.activated[name] = ActivatedSkill(name=name, turn=turn, allowed_tools=tuple(allowed_tools or ()))
        return self.activated[name]

    def note_reactivation_attempt(self, name: str) -> None:
        """Increment the re-activation counter for *name* (for metrics/telemetry)."""
        if name in self.activated:
            self.activated[name].notices += 1

    def mark_deactivated(self, name: str) -> bool:
        """Unpin *name* so it is no longer in force. Returns True if it was active."""
        return self.activated.pop(name, None) is not None

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def is_activated(self, name: str) -> bool:
        return name in self.activated

    def get(self, name: str) -> ActivatedSkill | None:
        return self.activated.get(name)

    def activated_names(self) -> list[str]:
        return list(self.activated)

    def __len__(self) -> int:
        return len(self.activated)

    def __bool__(self) -> bool:
        return bool(self.activated)

    def __repr__(self) -> str:
        return f"SkillSessionState(activated={self.activated_names()})"
