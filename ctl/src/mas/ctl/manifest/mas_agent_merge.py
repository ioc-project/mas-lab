#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Merge MAS workflow onto the entry agent manifest at run-mas bootstrap."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mas.ctl.infra.identities import (
    agency_ids,
    agency_row_id,
    node_links,
    workflow_links,
    workflow_node_index,
    workflow_peers,
)
from mas.ctl.manifest.agency_groups import count_copy_ids, group_members, name_after_id, name_group_member
from mas.ctl.overlay.merge import (
    _plugin_entry_key,
    merge_agent_overlay,
    ops_dict,
)
from mas.runtime.boundary.agentcomm.protocol import AgentCommContract
from mas.runtime.boundary.agentcomm.routing import AgentCommRoute
from mas.runtime.boundary.context.manifest_context import routing_description_from_agent
from mas.runtime.boundary.delegation.policy import reachable_peers
from mas.runtime.contracts.tool_semantics import existing_attr
from mas.runtime.engine.leaf import leaf_engine
from mas.runtime.engine.llm_live import LiveLlmEngine
from mas.runtime.engine.tools import resolve_manifest_tool_refs
from mas.runtime.registry import get_registry

logger = logging.getLogger(__name__)


def _load_agent_yaml(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    from mas.runtime.secrets import load_checked_document

    return load_checked_document(path)


def _tool_ref_key(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("ref") or item.get("name") or "")
    return str(item)


def _merge_tool_ref_list(existing: list[Any], added: list[Any]) -> list[Any]:
    out = list(existing)
    seen = {_tool_ref_key(t) for t in out if _tool_ref_key(t)}
    for item in added:
        key = _tool_ref_key(item)
        if not key:
            logger.warning(
                "tool list entry has no ref/name; merging without dedup key: %r",
                item,
            )
            out.append(copy.deepcopy(item))
            continue
        if key not in seen:
            out.append(copy.deepcopy(item))
            seen.add(key)
    return out


def _merge_agency_entry_tools(existing: list[Any], incoming: Any) -> list[Any]:
    """Merge an agency-entry's inline ``tools`` override onto the base list.

    A plain list is an ADD (dedup-merged onto existing) — unchanged,
    long-standing behavior (see ``_merge_tool_ref_list``). An
    ``{"$op": {...}}`` value additionally supports ``remove``/``replace``/
    ``clear`` — the same sugar ``tools: {"$op": {"remove": [...]}}`` already
    means at the overlay-patch level (``ctl/overlay/merge.py``), now also
    available here: this is the mechanism that replaces the old, separate
    ``tools_remove`` field for agency-entry inline overrides too (removed as
    a concept — a plain list previously fed straight to ``list(val)`` would
    have silently mangled an ``$op`` dict into its key names, so this isn't
    a behavior change for anyone actually relying on ``$op`` here; nothing
    could have).
    """
    ops = ops_dict(incoming)
    if ops is None:
        return _merge_tool_ref_list(existing, list(incoming))
    result = list(existing)
    if ops.get("clear") is True:
        result = []
    if "replace" in ops:
        result = list(ops.get("replace") or [])
    if "remove" in ops:
        to_remove = {_tool_ref_key(t) for t in (ops.get("remove") or [])}
        result = [t for t in result if _tool_ref_key(t) not in to_remove]
    if "add" in ops:
        result = _merge_tool_ref_list(result, list(ops.get("add") or []))
    return result


@dataclass(frozen=True)
class MasIndex:
    """What compiling one agent reads off the MAS, built once for all the agents of a compile.

    Without it each agent scans the whole MAS again, and a ``count`` of n makes that n times n.
    ``groups`` is each group with its members, ``groups_of`` each agent with the groups it is in, ``rank`` the
    position of a group, ``nodes`` the workflow nodes by name, ``entries`` the agency rows by id and ``copies`` the
    ids ``count`` made.
    """

    groups: dict[str, list[str]]
    groups_of: dict[str, list[str]]
    rank: dict[str, int]
    nodes: dict[str, dict[str, Any]]
    entries: dict[str, dict[str, Any]]
    copies: frozenset[str]


def index_mas(mas: dict[str, Any]) -> MasIndex:
    """The :class:`MasIndex` of an expanded MAS document."""
    groups = group_members(mas if "spec" in mas else {"spec": mas})
    groups_of: dict[str, list[str]] = {}
    for gid, members in groups.items():
        for member in members:
            groups_of.setdefault(member, []).append(gid)
    return MasIndex(
        groups,
        groups_of,
        {gid: i for i, gid in enumerate(groups)},
        workflow_node_index(mas),
        _agency_entries_by_id(mas),
        frozenset(count_copy_ids(mas)),
    )


def _agency_entries_by_id(mas_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Index agency/spec.agents rows by id or name.

    ``spec.agency.agents`` is consulted before ``spec.agents``; the first row
    for a given id wins when both lists declare the same agent.
    """
    spec = mas_config.get("spec") or mas_config
    buckets = [
        (spec.get("agency") or {}).get("agents") or [],
        spec.get("agents") or [],
    ]
    by_id: dict[str, dict[str, Any]] = {}
    for agents in buckets:
        for entry in agents:
            if not isinstance(entry, dict):
                continue
            aid = agency_row_id(entry)
            if aid and aid not in by_id:
                by_id[aid] = entry
    return by_id


def find_agency_entry(mas_config: dict[str, Any] | None, agent_id: str) -> dict[str, Any] | None:
    """Return the agency/spec.agents list row for *agent_id*, if present."""
    if not mas_config or not agent_id:
        return None
    return _agency_entries_by_id(mas_config).get(agent_id)


def _entry_val(entry: dict[str, Any], entry_spec: dict[str, Any], field: str) -> Any:
    val = entry.get(field)
    return val if val is not None else entry_spec.get(field)


def _plugin_list_as_add(value: Any) -> Any:
    """Union a plain plugin list onto the agent YAML list (upsert by plugin id).

    Agency-entry inline ``governance`` / ``observability`` used to replace the
    agent YAML list. Agent overlays that fan out onto a MAS must keep other
    plugins the agent already declared. Same plugin id is replaced by the
    overlay stanza (so ``sample_governance`` plus policies overwrites a bare
    ``sample_governance`` string). An explicit empty list still clears.
    ``$op`` values pass through.
    """
    if ops_dict(value) is not None:
        return copy.deepcopy(value)
    if isinstance(value, list):
        if not value:
            return {"$op": {"clear": True}}
        keys = [_plugin_entry_key(item) for item in value]
        return {"$op": {"remove": [k for k in keys if k], "add": copy.deepcopy(value)}}
    return copy.deepcopy(value)


def _patch_from_agency_entry(agency_entry: dict[str, Any]) -> dict[str, Any]:
    """Read leftover Agent fields off an agency row (pre-fix composed MAS)."""
    entry_spec = agency_entry.get("spec")
    if not isinstance(entry_spec, dict):
        entry_spec = {}
    patch: dict[str, Any] = {}
    for field in (
        "skills",
        "tools",
        "context",
        "description",
        "design_pattern",
        "context_manager",
        "assembler",
        "memory",
        "governance",
        "observability",
        "memory_seed",
        "llm",
        "budget",
    ):
        val = _entry_val(agency_entry, entry_spec, field)
        if val is not None:
            patch[field] = copy.deepcopy(val)
    for key, val in entry_spec.items():
        if key not in patch:
            patch[key] = copy.deepcopy(val)
    return patch


def apply_agency_entry_overlay(
    agent_manifest: dict[str, Any],
    agency_entry: dict[str, Any],
    *,
    mas_config: dict[str, Any] | None = None,
    agent_patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge an overlay's per-agent patch onto a loaded agent manifest.

    Pass *agent_patch* from :func:`mas.ctl.overlay.merge.loaded_agent_patches`
    (compile / compose collect these after each overlay). Leftover Agent
    fields on *agency_entry* still apply when the caller passes them
    explicitly (stacked bench rows). The MAS agency row itself stays
    ``{id, ref}``; nothing is read from the MAS document.
    """
    _ = mas_config
    out = copy.deepcopy(agent_manifest)
    patch = agent_patch
    if patch is None:
        patch = _patch_from_agency_entry(agency_entry)
    if not patch:
        return out

    normalized = copy.deepcopy(patch)
    for field in ("governance", "observability"):
        if field in normalized:
            normalized[field] = _plugin_list_as_add(normalized[field])
    merged = merge_agent_overlay(out, {"spec": {"patch": normalized}})
    spec = merged.setdefault("spec", {})

    # Tools keep agency-entry semantics (plain list = ADD; $op.remove matches
    # by ref). merge_agent_overlay's list_ops compares items by identity.
    tools_val = patch.get("tools")
    if tools_val is not None:
        base_tools = list((agent_manifest.get("spec") or {}).get("tools") or [])
        spec["tools"] = _merge_agency_entry_tools(base_tools, tools_val)

    memory_seed = patch.get("memory_seed")
    if memory_seed:
        existing_seed = list((agent_manifest.get("spec") or {}).get("memory_seed") or [])
        spec["memory_seed"] = existing_seed + list(copy.deepcopy(memory_seed))

    return merged


def apply_loaded_agent_patch(
    agent_manifest: dict[str, Any],
    *,
    agent_id: str,
    agent_patches: dict[str, Any] | None,
    mas_config: dict[str, Any] | None = None,
    index: MasIndex | None = None,
) -> dict[str, Any]:
    """Apply a compose/compile per-agent overlay patch onto loaded Agent YAML. *index* is the MAS read once."""
    if index is None:
        agent_manifest = name_group_member(agent_manifest, agent_id=agent_id, mas_config=mas_config)
    elif agent_id in index.copies:
        agent_manifest = name_after_id(agent_manifest, agent_id)
    patch = (agent_patches or {}).get(str(agent_id))
    if not isinstance(patch, dict) or not patch:
        return agent_manifest
    from mas.ctl.overlay.merge import _LOADED_AGENT_OVERRIDES

    cli_overrides = list(patch.get(_LOADED_AGENT_OVERRIDES) or [])
    agent_patch = {key: value for key, value in patch.items() if key != _LOADED_AGENT_OVERRIDES}
    if index is not None:
        entry = index.entries.get(agent_id)
    else:
        entry = find_agency_entry(mas_config, agent_id) if mas_config else None
    result = (
        apply_agency_entry_overlay(agent_manifest, entry or {"id": agent_id}, agent_patch=agent_patch)
        if agent_patch
        else agent_manifest
    )
    if cli_overrides:
        from mas.ctl.overrides import apply_cli_overrides

        result = apply_cli_overrides(result, cli_overrides, root="agent")
    return result


def _peer_manifests_for_ids(
    mas_config: dict[str, Any],
    *,
    mas_base_dir: Path,
    peer_ids: list[str],
) -> dict[str, dict[str, Any]]:
    by_id = _agency_entries_by_id(mas_config)
    out: dict[str, dict[str, Any]] = {}
    for peer_id in peer_ids:
        entry = by_id.get(peer_id)
        if not entry:
            continue
        ref = entry.get("ref")
        if not isinstance(ref, str) or not ref.strip():
            continue
        path = (mas_base_dir / ref).resolve()
        peer_manifest = _load_agent_yaml(path)
        if peer_manifest is None:
            logger.warning("peer agent %r manifest not found: %s", peer_id, path)
            continue
        out[peer_id] = apply_agency_entry_overlay(peer_manifest, entry, mas_config=mas_config)
    return out


def compile_agent_spec(
    agent_manifest: dict[str, Any],
    workflow: dict[str, Any],
    *,
    agent_id: str = "",
    mas: dict[str, Any] | None = None,
    index: MasIndex | None = None,
) -> None:
    """Write this agent's own next hops into its spec, in place. *index* is the MAS read once, for a compile of many.

    The MAS manifest is shorthand. The runtime reads the agent's spec: ``spec.communication.peers`` lists the
    next hops it may reach (each ``{id}``, which the running spec can mark unavailable). A spec that already
    declares ``communication.peers`` keeps them. With the MAS document it also writes the groups the agent can
    send to (``communication.groups``); a ``groups`` the spec already declares is kept.
    """
    spec = agent_manifest.setdefault("spec", {})
    self_id = agent_id.strip() or str((agent_manifest.get("metadata") or {}).get("name") or "").strip()
    if not self_id:
        return  # no identity, no next hops to compile: the agent keeps the shorthand it was given
    if index is None:
        delegates, reachable = workflow_links({"spec": {"workflow": workflow}}, self_id)
    else:
        delegates, reachable = node_links(index.nodes.get(self_id), self_id)
    # a link a topology gives without a delegates_to is a peer the agent can send to, with no delegation tool
    peers = [{"id": peer} for peer in delegates] + [{"id": peer, "delegate": False} for peer in reachable]
    communication = spec.setdefault("communication", {})
    if isinstance(communication, dict) and "peers" not in communication:
        communication["peers"] = peers
    if mas is not None and isinstance(communication, dict):
        _write_groups(communication, spec.get("design_pattern"), mas, self_id, index or index_mas(mas))
        _write_send_api(spec, communication, mas, self_id)
        _write_receive_api(communication, mas, self_id)
        _check_send_api(spec, self_id)
        _check_turn_end(spec, mas, self_id)


def mas_reach(mas: dict[str, Any]) -> dict[str, Any]:
    """The address view of each agent of the MAS: the agents its workflow reaches."""
    from mas.ctl.manifest.agency_groups import group_members
    from mas.runtime.boundary.send_api import AddressView

    groups = group_members(mas if "spec" in mas else {"spec": mas})
    made = set(map(str, ((mas.get("spec", mas).get("agency") or {}).get("generated_groups")) or ()))  # not addresses
    groups = {g: m for g, m in groups.items() if g not in made}
    out: dict[str, Any] = {}
    for agent in agency_ids(mas):
        peers = tuple(workflow_peers(mas, agent))
        # the groups the run offers the agent (see ``_write_groups``): the view counts them as addresses
        shown = {g: tuple(m) for g, m in groups.items() if set(m) - {agent} and (set(m) <= set(peers) or agent in m)}
        out[agent] = AddressView(peers, shown)
    return out


def _write_send_api(spec: dict[str, Any], communication: dict[str, Any], mas: dict[str, Any], self_id: str) -> None:
    """Write the send APIs this agent gets into its ``communication.send_api``.

    The MAS lists rows in ``spec.send_api``, each ``{type, agents?, ...params}``; ``agents`` (names or ``*`` patterns,
    default all) says who gets it. The agent's own ``communication.send_api`` replaces the MAS rows, unless it holds
    ``"$add"``: then the MAS rows go where ``"$add"`` stands and the agent's entries follow. With neither, a MAS that
    declares ``spec.topology`` gives ``send`` (and ``delegate_to`` when the agent has delegation peers); one that does
    not leaves the key out, which is ``delegate_to``. Compile is idempotent: the result is a plain list.
    """
    from fnmatch import fnmatchcase

    mas_spec = mas.get("spec", mas) if isinstance(mas, dict) else {}
    rows = mas_spec.get("send_api")
    if rows is not None and not isinstance(rows, list):
        raise ValueError("spec.send_api is a list of {type, agents?, ...params}")
    inherited: list[Any] = []
    for row in rows or []:
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            raise ValueError(f"spec.send_api rows are {{type, agents?, ...params}}, got {row!r}")
        scope = row.get("agents")
        if scope is not None and (not isinstance(scope, list) or not scope):
            raise ValueError("spec.send_api: `agents` is a non-empty list of names or patterns")
        if scope is None or any(fnmatchcase(self_id, str(pattern)) for pattern in scope):
            inherited.append({k: v for k, v in row.items() if k != "agents"})
    own = communication.get("send_api")
    if own is not None:
        if not isinstance(own, list):
            return  # reported by _check_send_api
        if "$add" in own:
            at = own.index("$add")
            communication["send_api"] = [*own[:at], *inherited, *(x for x in own[at + 1 :] if x != "$add")]
        return
    if inherited:
        communication["send_api"] = inherited
    elif mas_spec.get("topology") is not None:
        # a topology gives the model `send` over its addresses; `delegates_to` links (deprecated) keep `delegate_to`
        delegating = any(
            isinstance(p, dict) and p.get("delegate") is not False for p in communication.get("peers") or []
        )
        communication["send_api"] = ["send", "delegate_to"] if delegating else ["send"]


def _write_receive_api(communication: dict[str, Any], mas: dict[str, Any], self_id: str) -> None:
    """Give the agent the first MAS ``spec.receive_api`` row that names it, unless it sets its own.

    A row is ``{type, agents, params}`` (``agents``: names or ``*`` patterns, default every agent). An agent has one
    receive API, so its own ``communication.receive_api`` wins and the first matching row is the only one used.
    """
    from fnmatch import fnmatchcase

    mas_spec = mas.get("spec", mas) if isinstance(mas, dict) else {}
    rows = mas_spec.get("receive_api")
    if rows is None or "receive_api" in communication:
        return
    if not isinstance(rows, list):
        raise ValueError("spec.receive_api is a list of {type, agents?, params?}")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            raise ValueError(f"spec.receive_api rows are {{type, agents?, params?}}, got {row!r}")
        scope = row.get("agents")
        if scope is not None and (not isinstance(scope, list) or not scope):
            raise ValueError("spec.receive_api: `agents` is a non-empty list of names or patterns")
        if scope is None or any(fnmatchcase(self_id, str(pattern)) for pattern in scope):
            communication["receive_api"] = {k: v for k, v in row.items() if k != "agents"}
            return


def _check_turn_end(spec: dict[str, Any], mas: dict[str, Any], self_id: str) -> None:
    """The agent's ``turn_end`` must fit what every agent of the MAS reaches (a send with no ``to`` over several
    addresses, a cycle with no bound)."""
    if spec.get("turn_end") is not None:
        from mas.runtime.boundary.turn_end import build_turn_end

        build_turn_end(spec["turn_end"]).check(self_id, mas_reach(mas), spec)


def _check_send_api(spec: dict[str, Any], self_id: str) -> None:
    """``communication.send_api`` must name installed send APIs with parameters that fit them."""
    from mas.runtime.boundary.send_api import SendApiError, build_send_api

    communication = spec.get("communication")
    if not isinstance(communication, dict) or "send_api" not in communication:
        return  # the default send API needs no check
    try:
        build_send_api(spec)
    except SendApiError as exc:
        raise ValueError(f"agent {self_id!r}: communication.send_api: {exc}") from exc


def _write_groups(
    communication: dict[str, Any], binding: Any, mas: dict[str, Any], self_id: str, index: MasIndex
) -> None:
    """Write the groups the agent can send to, and check its address policies.

    A group is written when every member is one of the agent's peers (it can send to it) or the agent is a member
    (a send reaches the members that are its peers). A group the agent is not in and cannot
    reach whole, or whose only member it is, is left out. A group is written with the members that are the agent's
    peers: a send reaches no other, so an agent in a group of a thousand that has no peer in it holds none of them.

    A group named like the agent or one of its peers is an error: a send to that name would be ambiguous. An
    address policy must name an installed communication pattern with parameters that fit it. A pattern that
    sends to a group says how in ``design_pattern.params: {group, address}``; ``communication.address`` wins.
    """
    from mas.library.standard.lib.comm_pattern import CommPatternError, build_pattern

    reach_list = list(dict.fromkeys(str(p.get("id")) for p in communication.get("peers") or [] if isinstance(p, dict)))
    groups = index.groups
    clash = sorted(g for g in (self_id, *reach_list) if g in groups)
    if clash:
        raise ValueError(f"agent {self_id!r}: group {clash} has the same name as the agent or one of its peers")
    # per group, the peers in it; only the groups of the agent and of its peers are looked at
    inside: dict[str, list[str]] = {}
    for peer in reach_list:
        for gid in index.groups_of.get(peer, ()):
            inside.setdefault(gid, []).append(peer)
    mine = index.groups_of.get(self_id, ())
    addressable: dict[str, list[str]] = {}
    for gid in sorted({*inside, *mine}, key=index.rank.__getitem__):
        members = groups[gid]
        if members == [self_id]:
            continue
        peers_in = inside.get(gid, [])
        if len(peers_in) == len(members):
            addressable[gid] = list(members)
        elif gid in mine and peers_in:
            addressable[gid] = peers_in
    if addressable:
        communication.setdefault("groups", addressable)
        spec = mas.get("spec", mas)
        made = (spec.get("agency") or {}).get("generated_groups") if isinstance(spec, dict) else None
        generated = [g for g in addressable if g in (made or [])]
        if generated:
            communication.setdefault("generated_groups", generated)
    params = binding.get("params") if isinstance(binding, dict) else None
    if isinstance(params, dict) and isinstance(params.get("group"), str) and params.get("address") is not None:
        communication.setdefault("address", {}).setdefault(params["group"], params["address"])
    table = communication.get("address")
    if table is not None and not isinstance(table, dict):
        raise ValueError(f"agent {self_id!r}: communication.address maps a group name to an address policy")
    for group, policy in (table or {}).items():
        try:
            build_pattern(policy)
        except CommPatternError as exc:
            raise ValueError(f"agent {self_id!r}: communication.address.{group}: {exc}") from exc


def enrich_entry_agent_for_delegation(
    agent_manifest: dict[str, Any],
    mas_config: dict[str, Any],
    *,
    manifest_dir: Path | None = None,
    mas_base_dir: Path | None = None,
    agent_id: str = "",
) -> dict[str, Any]:
    """Compile the agent's own next hops from the MAS ``workflow``; resolve tool refs and peer descriptions."""
    out = copy.deepcopy(agent_manifest)
    mas_spec = mas_config.get("spec", mas_config) if isinstance(mas_config, dict) else {}
    wf = mas_spec.get("workflow")
    if isinstance(wf, dict):
        # the agent receives its own next hops; the MAS workflow itself stays in the MAS manifest
        out.setdefault("spec", {}).pop("workflow", None)
        compile_agent_spec(out, wf, agent_id=agent_id, mas=mas_config)
    if manifest_dir is not None:
        resolve_manifest_tool_refs(out, manifest_dir, inplace=True)
    return out


def has_standalone_send_api(manifest: dict[str, Any]) -> bool:
    """Whether the agent has a send API that needs no peer (``reply``): it is wired without peers."""
    from mas.runtime.boundary.send_api import build_send_api

    spec = manifest.get("spec") or {}
    if (spec.get("communication") or {}).get("send_api") is None:  # the default, delegate_to, needs peers
        return False
    return any(getattr(api, "standalone", False) for api in build_send_api(spec))


def wire_entry_engine_delegation(
    engine: Any,
    manifest: dict[str, Any],
    manifest_dir: Path,
    *,
    comm: AgentCommContract,
    entry_agent_id: str,
    mas_config: dict[str, Any] | None = None,
    mas_base_dir: Path | None = None,
    routes: dict[str, AgentCommRoute] | None = None,
    peers: list[str] | None = None,
    answers: Callable[[str, str, str], None] | None = None,
) -> None:
    """Bind the send path when this agent has peers.

    ``behavior.delegation_style: none`` hides leftover ``delegate_to_*``
    tools from the model. The send path still runs. ``use_tool_loop`` is enabled only when those tools are
    offered to the model. A manifest that set ``use_tool_loop=False`` is
    overridden with a warning in that case.
    """
    if engine is None:
        return
    leaf = leaf_engine(engine)
    leaf.manifest = manifest
    if isinstance(leaf, LiveLlmEngine):
        leaf.manifest_dir = manifest_dir
    if peers is None:
        peers = reachable_peers(manifest, agent_id=entry_agent_id)
    peer_manifests: dict[str, dict[str, Any]] = {}
    if isinstance(leaf, LiveLlmEngine) and peers and mas_config is not None and mas_base_dir is not None:
        peer_manifests = _peer_manifests_for_ids(mas_config, mas_base_dir=mas_base_dir, peer_ids=peers)
        leaf.delegation_peer_descriptions = {
            peer_id: desc
            for peer_id, manifest_doc in peer_manifests.items()
            if (desc := routing_description_from_agent(manifest_doc))
        }
    elif isinstance(leaf, LiveLlmEngine):
        leaf.delegation_peer_descriptions = None
    from mas.runtime.boundary.send_api import build_send_api
    from mas.runtime.engine.tools import spawn_subagent_params

    apis = build_send_api(manifest.get("spec"))
    # a subagent is an address too, and ``reply`` needs no peer
    if (
        not peers
        and spawn_subagent_params(manifest.get("spec")) is None
        and not any(getattr(api, "standalone", False) for api in apis)
    ):
        leaf.delegation = None
        return
    # ``delegation`` names the job slot, not a swappable backend — see
    # ``subagent_spawner.py`` for the parallel ``spawn_subagent`` slot. A user
    # wanting a different delegation implementation registers a plugin under
    # the same ``delegation`` name; swapping job identifiers is not a
    # supported axis.
    plugins = getattr(getattr(leaf, "tool_provider", None), "system_plugins", None)
    bound = plugins() if callable(plugins) else None
    shared = bound.state_for_capability("delegation") if bound is not None else None
    if shared is not None and callable(getattr(shared, "configure", None)):
        # the granted delegation plugin is the engine's delegation: one instance, one set of peers
        shared.configure(comm=comm, routes=routes, allowed_peers=peers, apis=apis)
        leaf.delegation = shared
    else:
        # Keep send wired when delegation_style is none: it hides tools from the
        # model, it does not remove the path a pattern uses to call a peer.
        leaf.delegation = get_registry().instantiate_by_type(
            "engine_tool_provider",
            "delegation",
            comm=comm,
            routes=routes,
            allowed_peers=peers,
            apis=apis,
        )
    leaf.delegation.answers = answers  # the run's user mailbox: ``reply`` and a send to ``user`` land there
    from mas.ctl.executor.subagent_spawner import link_live_subagents

    link_live_subagents(engine)
    if not apis:
        return
    if hasattr(leaf, "use_tool_loop"):
        if not leaf.use_tool_loop:
            logger.warning(
                "entry agent %r: enabling use_tool_loop for dynamic delegation (%d peers)",
                entry_agent_id,
                len(peers),
            )
            leaf.use_tool_loop = True


def reset_engine_delegation(engine: Any) -> None:
    """Clear delegate caches at the start of each user turn."""
    seen: set[int] = set()
    for _ in range(8):
        if engine is None or id(engine) in seen:
            break
        seen.add(id(engine))
        delegation = existing_attr(engine, "delegation")
        reset_fn = existing_attr(delegation, "reset_session")
        if callable(reset_fn):
            reset_fn()
        inner = existing_attr(engine, "inner")
        if inner is None or inner is engine:
            break
        engine = inner
