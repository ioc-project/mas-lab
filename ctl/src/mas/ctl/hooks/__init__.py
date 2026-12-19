#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The contract of a lifecycle hook: a ctl-side plugin called when an agent or a run opens or closes.

A hook is a plugin of type ``lifecycle_hook``, built without arguments and run only by mas-ctl. It is a plain
constructor and destructor for something outside the process (a directory record, a route on a network layer).
``on`` is called with an event and a :class:`HookContext`. There is no state file and no command; the events are
the trigger. A hook never reads the process environment: a secret is revealed through ``ctx.reveal`` and a child
process may inherit ``ctx.host_env`` only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

from mas.ctl.compose.models import ResolvedInfra
from mas.runtime.secrets import SecretRef

LIFECYCLE_HOOK_TYPE = "lifecycle_hook"

AGENT_OPENED = "agent.opened"
AGENT_CLOSED = "agent.closed"
RUN_STARTED = "run.started"
RUN_ENDED = "run.ended"
AGENT_FAILED = "agent.failed"
RUN_FAILED = "run.failed"
EVENTS = (AGENT_OPENED, AGENT_CLOSED, AGENT_FAILED, RUN_STARTED, RUN_ENDED, RUN_FAILED)
# Told once, after the fact: nothing undoes them, and a hook that fails on one never stops what already failed.
FAILURES = frozenset({AGENT_FAILED, RUN_FAILED})
# The event that undoes each opening event.
CLOSES = {AGENT_CLOSED: AGENT_OPENED, RUN_ENDED: RUN_STARTED}
OPENINGS = frozenset(CLOSES.values())

# What a row's ``where`` can test. An ``agent.*`` event carries the agent attributes (and ``card.<path>``, a path into
# the agent card) and the run attributes; a ``run.*`` event carries the run attributes only.
AGENT_ATTRIBUTES = ("agent_id", "a2a_url", "mcp_url", "address", "did")
RUN_ATTRIBUTES = ("run.name", "run.version", "run.description", "run.entry_agent")
CARD_PREFIX = "card."


class HookError(RuntimeError):
    """A hook refused or failed. The text names the hook, the event and the error type, never the hook's own text."""


@dataclass(frozen=True)
class Binding:
    """One agent of the run, as the run exposes it. Plain data, nothing secret.

    ``name``, ``version`` and ``description`` are the MAS's (the agent's own manifest when there is no MAS document).
    ``a2a_url`` is the URL the A2A exposure is bound to (``agent.*``), else the agent's A2A Application row.
    ``mcp_url`` is its MCP Application row. ``address`` is the name the bottom layer of its chain gives the agent,
    when that layer names agents.
    ``did`` is the ``did`` of its Application row. ``card`` is the agent card the exposure serves, once it is known.
    """

    agent_id: str
    name: str = ""
    version: str = ""
    description: str = ""
    a2a_url: str | None = None
    mcp_url: str | None = None
    address: str | None = None
    did: str | None = None
    card: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class RunBinding:
    """The run as a whole: the MAS and the bindings of the agents it hosts (``agents``, in agency order)."""

    name: str = ""
    version: str = ""
    description: str = ""
    entry_agent: str = ""
    agents: tuple[Binding, ...] = ()


@dataclass(frozen=True)
class HookContext:
    """What a hook is handed besides the event. No environment, no state.

    ``binding`` is the agent the event is about (``agent.*``), ``None`` for ``run.*``. ``params`` are the row's,
    a secret one a ``SecretRef``. ``log`` masks every value ``reveal`` returned and never prints a traceback.
    ``blocking`` says whether the caller waits for the hook (the row's choice, else the plugin's).
    """

    event: str
    hook_id: str
    params: Mapping[str, Any]
    run: RunBinding
    binding: Binding | None
    infra: ResolvedInfra
    reveal: Callable[[SecretRef], str]
    host_env: Mapping[str, str]
    log: logging.Logger | logging.LoggerAdapter = field(default=logging.getLogger(__name__))
    blocking: bool = True  # whether the caller waits for this hook (the row's choice)

    @property
    def bindings(self) -> tuple[Binding, ...]:
        return self.run.agents


class LifecycleHook(Protocol):
    """One kind of hook. ``on`` is idempotent: the same event twice, or after a crash, leaves the same result."""

    kind: ClassVar[str]
    PARAMS_SCHEMA: ClassVar[dict[str, Any]]  # JSON schema of ``params``; an ``x-secret`` property must be a SecretRef
    events: ClassVar[frozenset[str]]  # the events it supports; a row may narrow them, never widen them

    def check(self, run: RunBinding, params: Mapping[str, Any]) -> list[str]:
        """Problems that make this MAS unfit for this hook (``"MAS field metadata.description is required"``).

        No side effect, no network. ``run`` has the bindings as the MAS and the infra give them, before anything is
        exposed. A hook with nothing to check returns ``[]``.
        """

    def on(self, event: str, ctx: HookContext) -> None:
        """Handle ``event``. Raise to fail; the row's ``on_error`` says what a failure does."""

    # Optional, for a blocking hook, on an opening event (``agent.opened``, ``run.started``): ``on`` is then the
    # first step. When every blocking hook of the event passed and the agent (or run) is really open, the runner calls
    # ``commit(event, ctx)`` on each; when one failed, or the open did not happen, it calls ``abort(event, ctx)`` on the
    # hooks already asked (and on the one that failed). A hook that
    # has neither is not called. A failure of either is only logged.
    #
    #     def commit(self, event: str, ctx: HookContext) -> None
    #     def abort(self, event: str, ctx: HookContext) -> None


def lifecycle_session(
    infra: ResolvedInfra | None,
    *,
    mas_config: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Mapping[str, Any]] | None = None,
    agent_ids: Iterable[str] = (),
    reveal: Callable[[SecretRef], str] | None = None,
    host_env: Mapping[str, str] | None = None,
) -> Any:
    """The :class:`~mas.ctl.hooks.runner.LifecycleSession` of a run, or None when the bound infra has no active hook.

    With no hook row nothing else is imported: the runner, the bindings and every plugin stay unloaded.
    """
    rows = list(getattr(infra, "active_hooks", None) or [])
    if infra is None or not rows:
        return None
    from mas.ctl.hooks.bindings import build_run_binding
    from mas.ctl.hooks.runner import LifecycleSession

    run = build_run_binding(infra, mas_config=mas_config, manifests=manifests, agent_ids=agent_ids)
    return LifecycleSession(rows, infra, run, reveal=reveal, host_env=host_env)
