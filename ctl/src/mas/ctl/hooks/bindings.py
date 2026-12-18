#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The bindings of a run: what each agent is called and where it is reached, from the MAS, the infra and the Flavour."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.hooks import Binding, RunBinding
from mas.ctl.infra.identities import agency_ids, chain_for, declared_entry_id


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def chain_address(infra: ResolvedInfra | None, agent_id: str) -> str | None:
    """The name the bottom layer of the agent's chain gives it, or None.

    A layer that names agents (it puts each under an identity, as ``<identity>/<agent_id>``) gives a name that differs
    from the bare agent id; a layer that does not gives the id back, and that is not an address. Nothing is guessed.
    """
    chain = chain_for(infra, agent_id)
    if not chain:
        return None
    from mas.library.standard.lib.stack import StackError
    from mas.library.standard.lib.stack.handle import agent_name, layer_classes

    try:
        name = agent_name(layer_classes([chain[0]])[0], chain[0].get("params") or {}, agent_id)
    except StackError:
        return None
    return name if name != agent_id else None


def build_run_binding(
    infra: ResolvedInfra | None,
    *,
    mas_config: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Mapping[str, Any]] | None = None,
    agent_ids: Iterable[str] = (),
) -> RunBinding:
    """The :class:`RunBinding` of ``agent_ids`` (the agency of ``mas_config`` when omitted), nothing exposed yet.

    Without a MAS document (``serve``, ``chat``, ``tui`` host one agent) the name, version and description are the
    entry agent's own manifest.
    """
    manifests = manifests or {}
    ids = [str(item) for item in agent_ids] or agency_ids(dict(mas_config) if mas_config else None)
    document = dict(mas_config) if mas_config else {}
    entry = declared_entry_id(document) or (ids[0] if ids else "")
    source = document or dict(manifests.get(entry) or {})
    meta = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
    spec = source.get("spec") if isinstance(source.get("spec"), dict) else {}
    name, version = str(meta.get("name") or ""), str(meta.get("version") or "")
    description = str(meta.get("description") or spec.get("description") or "")
    rows = (infra.applications if infra is not None else None) or {}
    bindings: list[Binding] = []
    for agent_id in ids:
        row = rows.get(agent_id) if isinstance(rows.get(agent_id), dict) else {}
        protocol, url = str(row.get("protocol") or ""), _text(row.get("url"))
        bindings.append(
            Binding(
                agent_id=agent_id,
                name=name,
                version=version,
                description=description,
                a2a_url=url if protocol == "a2a" else None,
                mcp_url=url if protocol == "mcp" else None,
                address=chain_address(infra, agent_id),
                did=_text(row.get("did")),
            )
        )
    return RunBinding(
        name=name,
        version=version,
        description=description,
        entry_agent=entry,
        agents=tuple(bindings),
    )
