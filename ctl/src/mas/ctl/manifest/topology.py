#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``spec.topology``: load the named ``topology`` plugin and write what it returns into the MAS.

``spec.topology`` is a shape (``topology: ring``) or ``{kind: star, params: {hub: boss, members: [boss, worker]}}``.
It never creates or renames agents: the roster is ``spec.agency``. ``members`` picks the agents the shape runs
over, by agent or group name (a group stands for its members, in the order it lists them); without it the
shape runs over the whole agency. ``hub`` names an agent or a one-member group, ``order`` and the ends of
each ``links`` pair name agents or groups. Groups are resolved here, so the plugin only sees agent ids. The plugin
(``mas.library.standard.lib.topology``) holds all the policy: it checks its parameters, expands the shape over
``spec.agency.agents`` and returns ``{peers, groups, entry}``. This hook only writes them where mas-ctl already
reads them: ``workflow.nodes[].peers``, ``spec.agency.groups`` and ``workflow.entry`` (when none is named).
"""

from __future__ import annotations

import copy
from typing import Any

from mas.ctl.infra.identities import agency_ids


class TopologySpecError(ValueError):
    """``spec.topology`` is not valid: unknown kind, parameters that do not fit, or a name that clashes."""


def _names(value: Any, groups: dict[str, Any], roster: list[str], where: str) -> list[str]:
    """Agent ids for a name or list of names, each an agent or a group."""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items or not all(isinstance(i, str) for i in items):
        raise TopologySpecError(f"{where} must be an agent or group name, or a non-empty list of them")
    out: list[str] = []
    for name in items:
        found = [name] if name in roster else list(groups.get(name) or [])
        if not found:
            raise TopologySpecError(f"{where} names {name!r}, which is neither an agent nor a group of the agency")
        out.extend(m for m in found if m not in out)
    return out


def resolve_groups(
    roster: list[str], groups: dict[str, Any], params: dict[str, Any]
) -> tuple[list[str], dict[str, Any]]:
    """The agents a shape runs over and its parameters with every group name replaced by agent ids."""
    out = dict(params)
    members = _names(params["members"], groups, roster, "topology members") if "members" in params else roster
    out.pop("members", None)
    if "hub" in params:
        hub = _names(params["hub"], groups, roster, "topology hub")
        if len(hub) != 1:
            raise TopologySpecError(f"topology hub names {len(hub)} agents; it must be one")
        out["hub"] = hub[0]
    if "order" in params:
        out["order"] = _names(params["order"], groups, roster, "topology order")
    if "links" in params:
        raw = params["links"]
        if not isinstance(raw, list) or not all(isinstance(p, list) and len(p) == 2 for p in raw):
            raise TopologySpecError("topology links must be a list of [from, to] pairs")
        directed = bool(params.get("directed", False))
        links: list[list[str]] = []
        seen: set[Any] = set()
        for pair_no, (a, b) in enumerate(raw):
            for x in _names(a, groups, roster, f"topology links[{pair_no}]"):
                for y in _names(b, groups, roster, f"topology links[{pair_no}]"):
                    key = (x, y) if directed else frozenset((x, y))
                    if (x != y or (a == b and a in roster)) and key not in seen:
                        seen.add(key)
                        links.append([x, y])
        out["links"] = links
    return members, out


def expand_topology(mas: dict[str, Any]) -> dict[str, Any]:
    """Return *mas* with ``spec.topology`` expanded; a document without one comes back unchanged. Idempotent."""
    from mas.library.standard.lib.topology import TOPOLOGY_TYPE, TopologyError
    from mas.runtime.registry import PluginUnavailable, get_registry

    spec = mas.get("spec")
    raw = spec.get("topology") if isinstance(spec, dict) else None
    if raw is None:
        return mas
    declared = {"kind": raw} if isinstance(raw, str) else raw
    kind = declared.get("kind") if isinstance(declared, dict) else None
    params = declared.get("params") or {} if isinstance(declared, dict) else None
    if not isinstance(kind, str) or not isinstance(params, dict):
        raise TopologySpecError("spec.topology is a shape name or {kind: <shape>, params: {...}}")
    registry = get_registry()
    info = registry.resolve_by_type(TOPOLOGY_TYPE, kind)
    if info is None:
        known = registry.list_names(TOPOLOGY_TYPE)
        raise TopologySpecError(f"spec.topology kind {kind!r} is not an installed topology plugin (known: {known})")
    roster = agency_ids(mas)
    agency_groups = spec["agency"].get("groups") if isinstance(spec.get("agency"), dict) else None
    try:
        members, params = resolve_groups(roster, agency_groups if isinstance(agency_groups, dict) else {}, params)
        plan = info.load_class()().plan(members, params)
    except (TopologyError, PluginUnavailable) as exc:
        raise TopologySpecError(f"spec.topology {kind}: {exc}") from exc

    out = copy.deepcopy(mas)
    out_spec = out["spec"]
    workflow = out_spec.setdefault("workflow", {})
    nodes = {str(n.get("id")): n for n in workflow.get("nodes") or [] if isinstance(n, dict)}
    for agent in roster:
        node = nodes.setdefault(agent, {"id": agent})
        delegated = set(node.get("delegates_to") or [])
        reach = list(dict.fromkeys([*plan.peers.get(agent, []), *(node.get("peers") or [])]))
        node["peers"] = [t for t in reach if t not in delegated]
        if not node["peers"]:
            del node["peers"]
    workflow["nodes"] = list(nodes.values())
    if plan.entry and not (workflow.get("entry") or out_spec.get("entry_agent")):
        workflow["entry"] = plan.entry
    agency = out_spec["agency"]
    existing = agency.get("groups") if isinstance(agency.get("groups"), dict) else {}
    clash = sorted(g for g in plan.groups if g in existing and existing[g] != plan.groups[g])
    if clash:
        raise TopologySpecError(f"spec.topology {kind}: groups {clash} are also declared in spec.agency.groups")
    if plan.groups:
        agency["groups"] = {**existing, **plan.groups}
        agency["generated_groups"] = list(dict.fromkeys([*(agency.get("generated_groups") or []), *plan.groups]))
    return out
