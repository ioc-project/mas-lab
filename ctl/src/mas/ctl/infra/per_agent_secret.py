#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``{per_agent_secret: NAME}`` in the params of an ``Identity`` record: one secret for each agent that uses the record.

For agent ``worker-17`` the reference binds to the plain ``{secret: NAME-worker-17}``. The runtime only ever sees the
plain reference. When the workspace ``secrets.generate`` lists ``NAME``, each derived name that is still missing is made
by that entry's generator plugin, once, before the run starts. Ctl alone does this; no secret is read, and no value is
held, logged or returned. A derived name is ``NAME``, ``-``, and the lowercased agent id, so a group of ``count: 1000``
needs no list of names anywhere.

The marker is its own key, not a flag beside ``secret:``, because a mapping with a ``secret`` key is a secret slot that
the runtime's manifest check owns.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.secrets import SecretRef, SecretRefError

KEY = "per_agent_secret"


class PerAgentError(ValueError):
    """A per-agent reference that cannot be bound. Value-free."""


def is_per_agent(raw: Any) -> bool:
    return isinstance(raw, Mapping) and set(raw) == {KEY}


def derived_name(base: str, agent: str) -> str:
    return f"{base}-{agent.lower()}"


def _base_name(raw: Mapping[str, Any]) -> str:
    inner = raw[KEY]
    return str(inner["name"] if isinstance(inner, Mapping) else inner)


def has_per_agent(params: Any) -> bool:
    return isinstance(params, Mapping) and any(is_per_agent(v) for v in params.values())


def bind_params(params: Mapping[str, Any], agent: str, made: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """*params* with each per-agent reference (a top-level value) turned into the plain reference of *agent*.

    ``made`` collects ``derived name -> (agent, base name)``; two agents that derive one name are refused.
    """
    out: dict[str, Any] = {}
    for key, value in params.items():
        if not is_per_agent(value):
            out[key] = value
            continue
        base = _base_name(value)
        name = derived_name(base, agent)
        inner = value[KEY]
        try:
            ref = SecretRef(name=name, key=str(inner.get("key") or "value") if isinstance(inner, Mapping) else "value")
        except SecretRefError as exc:
            raise PerAgentError(f"agent {agent!r}: per-agent secret {base!r} gives a bad name: {exc}") from None
        if made.get(name, (agent, base))[0] != agent:
            raise PerAgentError(
                f"agents {made[name][0]!r} and {agent!r} both derive the secret name {name!r}; ids that differ only in "
                "case cannot share a per-agent secret"
            )
        made[name] = (agent, base)
        out[key] = ref
    return out
