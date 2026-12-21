#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One-shot, bounded subagent spawn — engine-tool plugin.

Ctl wires ``EngineToolContext`` (materialize / run_turn / teardown). This
class never imports ctl.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, ClassVar

from mas.runtime.contracts.engine_tools import EngineToolBudgetExceeded, SubagentContract
from mas.runtime.system_plugins.grants import CREATE_SUBAGENT_TOOL, SPAWN_SUBAGENT_NAMES, STOP_SUBAGENT_TOOL

logger = logging.getLogger(__name__)
_NAME = re.compile(r"[A-Za-z0-9_-]+")
_MAX_NAME = 32  # delegate_to_<id> must stay a valid tool name (64 characters, no dots)


class SubagentSpawner(SubagentContract):
    """Materialize, run, and tear down one pre-authorized template per call."""

    # It starts a child agent per call: a spawn and a depth ceiling to keep, and children it may keep alive. The host
    # hands it these three calls and no others (see ``gated_engine_tool_context``).
    USES: ClassVar[frozenset[str]] = frozenset({"children"})

    def __init__(
        self,
        *,
        parent_agent_id: str,
        session_id: str,
        templates: dict[str, Any],
        context: Any,
        group: str = "subagents",
    ) -> None:
        self.parent_agent_id = parent_agent_id
        self.session_id = session_id
        self.templates = dict(templates)
        self.context = context
        self.group = group  # the group a kept subagent joins when the call names none
        self.kept: dict[str, str] = {}  # subagents kept alive: id -> template description
        self._group_of: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}  # background runs
        self._seq: dict[str, int] = {}  # generated names per template

    def live_addresses(self) -> dict[str, str]:
        """The subagents this agent keeps alive, as addresses (id -> description) for its send APIs."""
        return dict(self.kept)

    def live_groups(self) -> dict[str, tuple[str, ...]]:
        """The groups of the subagents kept alive: group -> member ids."""
        out: dict[str, list[str]] = {}
        for child_id, group in self._group_of.items():
            out.setdefault(group, []).append(child_id)
        return {group: tuple(members) for group, members in out.items()}

    def _observability(self) -> Any:
        return self.context.observability_of(self.parent_agent_id)

    def _record_spawn_refused(self, template_id: str) -> None:
        """A spawn refused by the depth or spawn-count budget is a ``limit_applied`` event, never a silent refusal."""
        record = getattr(self._observability(), "record_session", None)
        if not callable(record):
            logger.warning("spawn refused for %r: depth or spawn-count budget exceeded", template_id)
            return
        record(
            "limit_applied",
            limit="spawn_budget",
            action="refuse",
            template=template_id,
            parent_id=self.parent_agent_id,
            depth=getattr(self.context, "depth", None),
        )

    def _record_spawn_start(
        self,
        tool_name: str,
        template_id: str,
        task: str,
        *,
        correlation_id: int,
        caller_call_id: str,
        child_id: str = "",
    ) -> None:
        obs = self._observability()
        record = getattr(obs, "record_engine_io", None)
        if not callable(record):
            return
        record(
            correlation_id=correlation_id,
            op="SPAWN",
            tool_name=tool_name,
            category="spawn.subagent",
            template=template_id,
            task=task,
            child_id=child_id,
            parent_call_id=caller_call_id,
            tool_arguments={"template": template_id, "task": task},
        )

    def _record_spawn_end(
        self,
        tool_name: str,
        template_id: str,
        *,
        correlation_id: int,
        caller_call_id: str,
        child_id: str = "",
        text: str = "",
    ) -> None:
        obs = self._observability()
        record = getattr(obs, "record_engine_io_return", None)
        if not callable(record):
            return
        record(
            correlation_id=correlation_id,
            op="SPAWN",
            tool_name=tool_name,
            category="spawn.subagent",
            template=template_id,
            child_id=child_id,
            parent_call_id=caller_call_id,
            text=text,
            response_kind="TOOL_RESULT",
        )

    def is_subagent_tool(self, tool_name: str) -> bool:
        return tool_name in SPAWN_SUBAGENT_NAMES

    def claims(self, tool_name: str, *, ctx: Any = None) -> bool:
        return self.is_subagent_tool(tool_name)

    async def acall(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ctx: Any = None,
        correlation_id: int = 0,
        caller_call_id: str = "",
    ) -> str:
        if not self.is_subagent_tool(tool_name):
            return f"[spawn_subagent] unsupported tool {tool_name!r}"
        if tool_name == STOP_SUBAGENT_TOOL:
            return self.stop(str(arguments.get("id") or ""))
        return await self.aspawn(
            str(arguments.get("template") or ""),
            str(arguments.get("task") or ""),
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            tool_name=tool_name,
            name=str(arguments.get("name") or ""),
            keep=arguments.get("keep") is True,
            group=str(arguments.get("group") or ""),
            background=arguments.get("background") is True,
        )

    def stop(self, child_id: str) -> str:
        """Release a subagent this agent kept alive."""
        if child_id not in self.kept:
            return f"[spawn_subagent] {child_id!r} is not a subagent you keep"
        del self.kept[child_id]
        self._group_of.pop(child_id, None)
        task = self._tasks.pop(child_id, None)
        if task is not None:
            task.cancel()
        self.context.teardown_instance(child_id)
        return f"[spawn_subagent] {child_id} stopped"

    def close(self) -> None:
        """End every subagent this agent keeps, background runs included."""
        for child_id in list(self.kept):
            self.stop(child_id)

    async def aspawn(
        self,
        template_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        tool_name: str = CREATE_SUBAGENT_TOOL,
        name: str = "",
        keep: bool = False,
        group: str = "",
        background: bool = False,
    ) -> str:
        """Run one template. By default for one turn, then it is removed.

        ``keep`` (implied by ``name`` and ``background``) keeps the child alive as an address, ``<parent>-<name>``
        or a generated id that the result states; the parent continues it by sending to it and ends it with
        ``stop_subagent``. A kept child joins ``group`` (default: the manifest's, ``subagents``). With
        ``background`` the call returns at once and the child's answer is delivered to the parent's inbox.
        """
        template = self.templates.get(template_id)
        if template is None:
            return f"[spawn_subagent] unknown template {template_id!r}"
        task = task.strip()
        if not task:
            return "[spawn_subagent] task must not be empty"
        keep = keep or bool(name) or background
        group = group or self.group
        if (name and not _NAME.fullmatch(name)) or not _NAME.fullmatch(group) or len(name) > _MAX_NAME:
            return f"[spawn_subagent] name and group are letters, digits, - and _ (name at most {_MAX_NAME})"
        if keep and not getattr(self.context, "can_keep", lambda: True)():
            return "[spawn_subagent] keep, name and background need the MAS communication stack (mas-ctl run-mas)"
        if keep and not name:  # an address is a tool-name part: no dots, so the id is <parent>-<template>-<n>
            self._seq[template_id] = self._seq.get(template_id, 0) + 1
            name = f"{template_id}-{self._seq[template_id]}"[:_MAX_NAME]
        if name and f"{self.parent_agent_id}-{name}" in self.kept:
            return f"[spawn_subagent] {self.parent_agent_id}-{name} exists: send to it, or stop it first"
        child_id = ""
        text = ""
        try:
            child_id = self.context.spawn_instance(
                template.manifest,
                template_id=template_id,
                manifest_dir=template.path.parent,
                **({"name": name} if name else {}),
            )
        except EngineToolBudgetExceeded:
            self._record_spawn_refused(template_id)
            return "[spawn_subagent] blocked: depth or spawn-count budget exceeded"
        except Exception:
            logger.exception("spawn_subagent template %r could not be materialized", template_id)
            return f"[spawn_subagent] {template_id!r} failed"
        self._record_spawn_start(
            tool_name,
            template_id,
            task,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            child_id=child_id,
        )
        if background:
            self._keep(child_id, template, group)
            self._tasks[child_id] = asyncio.create_task(
                self._run_in_background(child_id, template_id, task, correlation_id, caller_call_id, tool_name)
            )
            return (
                f"[subagent {child_id} started in the background in group {group}: its answer will arrive in your "
                "inbox; send to it meanwhile, stop_subagent to end it]"
            )
        try:
            text = await self.context.arun_turn(
                child_id,
                task,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
            )
            if keep:
                self._keep(child_id, template, group)
                text += (
                    f"\n[subagent {child_id} kept in group {group}: send to it to continue, stop_subagent to end it]"
                )
            return text
        except Exception:
            logger.exception("spawn_subagent template %r failed", template_id)
            text = f"[spawn_subagent] {template_id!r} failed"
            return text
        finally:
            self._record_spawn_end(
                tool_name,
                template_id,
                correlation_id=correlation_id,
                caller_call_id=caller_call_id,
                child_id=child_id,
                text=text,
            )
            if child_id not in self.kept:
                self.context.teardown_instance(child_id)

    def _keep(self, child_id: str, template: Any, group: str) -> None:
        self.kept[child_id] = template.description or child_id
        self._group_of[child_id] = group

    async def _run_in_background(
        self,
        child_id: str,
        template_id: str,
        task: str,
        correlation_id: int,
        caller_call_id: str,
        tool_name: str,
    ) -> None:
        """Run the child's turn; when it ends (and the child was not stopped), put its answer in the parent's inbox."""
        try:
            text = await self.context.arun_turn(
                child_id, task, correlation_id=correlation_id, caller_call_id=caller_call_id
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("background subagent %r failed", child_id)
            text = f"[spawn_subagent] {child_id} failed"
        self._record_spawn_end(
            tool_name,
            template_id,
            correlation_id=correlation_id,
            caller_call_id=caller_call_id,
            child_id=child_id,
            text=text,
        )
        self._tasks.pop(child_id, None)
        deliver = getattr(self.context, "deliver", None)
        if child_id in self.kept and callable(deliver):
            deliver(self.parent_agent_id, child_id, text)
