#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Who rides the Flavour's ``agent_comm`` chain, and the name each agent has on it."""

from __future__ import annotations

from typing import Any

from mas.ctl.compose.models import ResolvedInfra


def declared_entry_id(mas_config: dict[str, Any] | None) -> str:
    """The entry agent the MAS names: ``spec.entry_agent`` or ``workflow.entry``.

    Omitted, Control ``$entry`` matches nobody. :func:`entry_agent_id` still falls
    back to the first agency row when a session has to pick someone to run.
    """
    spec = _spec(mas_config)
    if isinstance(spec.get("entry_agent"), str) and spec["entry_agent"].strip():
        return spec["entry_agent"].strip()
    workflow = spec.get("workflow") if isinstance(spec.get("workflow"), dict) else {}
    entry = workflow.get("entry")
    return str(entry).strip() if entry else ""


def agency_row_id(row: Any) -> str:
    """Id of an agency row. An inline Agent is named by ``metadata.name``; any other row by ``id``, then ``name``."""
    if not isinstance(row, dict):
        return str(row or "").strip()
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    inline = str(row.get("kind") or "").lower() == "agent" or "metadata" in row
    order = (meta.get("name"), row.get("id"), row.get("name")) if inline else (row.get("id"), row.get("name"))
    return str(next((v for v in order if v), "")).strip()


def entry_agent_id(mas_config: dict[str, Any] | None) -> str:
    """Resolve the MAS entry agent id from mas config."""
    declared = declared_entry_id(mas_config)
    if declared:
        return declared
    spec = _spec(mas_config)
    agency = spec.get("agency") if isinstance(spec.get("agency"), dict) else {}
    agents = agency.get("agents") or spec.get("agents") or []
    if agents and isinstance(agents[0], dict):
        return agency_row_id(agents[0]) or "agent"
    return "agent"


def agency_ids(mas_config: dict[str, Any] | None) -> list[str]:
    """The agent ids of a MAS config's agency, in order."""
    spec = _spec(mas_config)
    agency = spec.get("agency") if isinstance(spec.get("agency"), dict) else {}
    out: list[str] = []
    for row in agency.get("agents") or []:
        agent_id = agency_row_id(row)
        if agent_id:
            out.append(agent_id)
    return out


def _clean_targets(node: dict[str, Any], key: str, me: str, skip: list[str]) -> list[str]:
    out: list[str] = []
    for target in node.get(key) or []:
        peer = str(target or "").strip()
        if peer and peer != me and peer not in out and peer not in skip:
            out.append(peer)
    return out


def workflow_node_index(mas_config: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The workflow nodes by name: a node answers to its ``agent`` and to its ``id``, the first one listed wins."""
    workflow = _spec(mas_config).get("workflow")
    out: dict[str, dict[str, Any]] = {}
    for node in (workflow.get("nodes") or []) if isinstance(workflow, dict) else []:
        if isinstance(node, dict):
            for name in (str(node.get("agent") or "").strip(), str(node.get("id") or "").strip()):
                if name:
                    out.setdefault(name, node)
    return out


def node_links(node: dict[str, Any] | None, agent_id: str) -> tuple[list[str], list[str]]:
    """``(delegates, peers_only)`` of one workflow node, see :func:`workflow_links`."""
    if node is None:
        return [], []
    me = agent_id.strip()
    delegates = _clean_targets(node, "delegates_to", me, [])
    return delegates, _clean_targets(node, "peers", me, delegates)


def workflow_links(mas_config: dict[str, Any] | None, agent_id: str) -> tuple[list[str], list[str]]:
    """What ``agent_id`` reaches, read from its MAS workflow node: ``(delegates, peers_only)``.

    ``delegates`` is the node's ``delegates_to`` (delegation: the model is offered a tool). ``peers_only`` is its
    ``peers`` that ``delegates_to`` does not name (reachable, no tool). This is where the MAS manifest is read:
    mas-ctl compiles the result into the agent's own ``spec.communication.peers``; the runtime never reads the
    workflow.
    """
    return node_links(workflow_node_index(mas_config).get(agent_id.strip()), agent_id)


def workflow_peers(mas_config: dict[str, Any] | None, agent_id: str) -> list[str]:
    """Every agent ``agent_id`` reaches, delegates first (see :func:`workflow_links`)."""
    delegates, peers = workflow_links(mas_config, agent_id)
    return delegates + peers


def peers_of(mas_config: dict[str, Any] | None, agent_ids: list[str]) -> dict[str, set[str]]:
    """The agents each of ``agent_ids`` delegates to; an agent that delegates to no one is left out."""
    out: dict[str, set[str]] = {}
    for agent_id in agent_ids:
        targets = set(workflow_peers(mas_config, agent_id))
        if targets:
            out[agent_id] = targets
    return out


def chain_attachments(infra: ResolvedInfra | None) -> tuple[set[str], set[str]]:
    """Agents served here on a Flavour chain (``listen``) and agents dialled over one (``connect``)."""
    served: set[str] = set()
    used: set[str] = set()
    for agent_id, usage in ((infra.agent_usage or {}) if infra is not None else {}).items():
        if "listen" in usage:
            served.add(agent_id)
        if "connect" in usage:
            used.add(agent_id)
    return served, used


def has_chain(infra: ResolvedInfra | None) -> bool:
    """True when the Flavour puts some agent on a chain."""
    return infra is not None and bool(infra.agent_chains or infra.agent_input_chains)


def input_chain_for(infra: ResolvedInfra | None, agent_id: str) -> list[dict[str, Any]]:
    """The chain ``agent_id`` receives user input on, or ``[]`` when it has none."""
    if infra is None:
        return []
    return list((infra.agent_input_chains or {}).get(agent_id) or [])


def chain_for(infra: ResolvedInfra | None, agent_id: str) -> list[dict[str, Any]]:
    """The chain ``agent_id`` is served and dialled on, or ``[]`` when it is on none."""
    if infra is None:
        return []
    return list((infra.agent_chains or {}).get(agent_id) or [])


def chain_name(chain: list[dict[str, Any]]) -> str:
    """The rows of a chain, bottom first, as one name for handles, logs and errors.

    A chain whose params differ per agent (``{agent}``, ``bind.agents.<id>.params``) is named per agent.
    """
    if chain and chain[0].get("chain"):
        return str(chain[0]["chain"])
    return "+".join(str(layer.get("row") or layer.get("type")) for layer in chain)


def agent_chains(
    agent_id: str, *, peers: dict[str, set[str]], infra: ResolvedInfra | None
) -> list[list[dict[str, Any]]]:
    """The distinct chains ``agent_id`` joins: its own when it is served here, and each target's chain it sends on."""
    if not has_chain(infra):
        return []
    served, used = chain_attachments(infra)
    chains: dict[str, list[dict[str, Any]]] = {}
    if agent_id in served:
        own = chain_for(infra, agent_id)
        chains[chain_name(own)] = own
    for target in sorted((peers.get(agent_id) or set()) & used):
        chain = chain_for(infra, target)
        if chain:
            chains.setdefault(chain_name(chain), chain)
    return [chain for chain in chains.values() if chain]


def chain_identities(
    agent_ids: list[str], *, peers: dict[str, set[str]], infra: ResolvedInfra | None
) -> dict[str, str]:
    """Each linked agent's name on the bottom layer of the chains it joins (comma-joined when several)."""
    from mas.library.standard.lib.stack.handle import agent_name, layer_classes

    out: dict[str, str] = {}
    for agent_id in agent_ids:
        names: list[str] = []
        for chain in agent_chains(agent_id, peers=peers, infra=infra):
            bottom = chain[0]
            name = agent_name(layer_classes([bottom])[0], bottom.get("params") or {}, agent_id)
            if name not in names:
                names.append(name)
        if names:
            out[agent_id] = ", ".join(names)
    return out


def _spec(mas_config: dict[str, Any] | None) -> dict[str, Any]:
    root = mas_config or {}
    spec = root.get("spec") if isinstance(root.get("spec"), dict) else root
    return spec if isinstance(spec, dict) else {}
