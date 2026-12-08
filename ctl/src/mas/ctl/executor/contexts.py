#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One agent instance per (agent, context id): what lets an agent run two contexts at once.

An agent runs one turn at a time in a context. Two contexts of one agent (two delegations from different callers,
or a delegation that comes back to its starter) must run side by side, so each context has its own kernel, as an
A2A conversation does. The first context of an agent takes the instance the run already built; every other context
gets a new one from the instance's ``conversation_factory``, wired to its peers as the first is. An agent that
cannot be rebuilt keeps one instance for all its contexts: its turns then queue, as before.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class ContextPool:
    """The instances of one run by (agent, context). ``claim`` gives a context the instance already built."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner: dict[str, str] = {}  # agent -> the context that holds the instance the run built
        self._children: dict[tuple[str, str], Any] = {}
        self._wiring: dict[str, Callable[[Any], None]] = {}

    def claim(self, agent_id: str, context: str = "") -> None:
        """The instance built for ``agent_id`` serves ``context`` (an entry agent serves the user's default one)."""
        with self._lock:
            self._owner.setdefault(str(agent_id), str(context))

    def wiring(self, agent_id: str, wire: Callable[[Any], None]) -> None:
        """How a new instance of ``agent_id`` is given its peers, delegation and subagents."""
        with self._lock:
            self._wiring[str(agent_id)] = wire

    def instance(self, agent_id: str, context: str, base: Any) -> Any:
        agent, ctx = str(agent_id), str(context)
        with self._lock:
            owner = self._owner.setdefault(agent, ctx)
            if owner == ctx:
                return base
            child = self._children.get((agent, ctx))
            if child is not None:
                return child
            factory = getattr(base, "conversation_factory", None)
            if factory is None:
                return base
            child = factory()
            wire = self._wiring.get(agent)
            if wire is not None:
                wire(child)
            self._children[(agent, ctx)] = child
            return child

    def close(self) -> None:
        with self._lock:
            children = list(self._children.values())
            self._children.clear()
        for child in children:
            plugin_set = getattr(child, "obs_plugin_set", None)
            for closer in (getattr(plugin_set, "close", None), getattr(child, "conversation_close", None)):
                if callable(closer):
                    try:
                        closer()
                    except Exception:
                        logger.exception("failed to close the instance of a context")
