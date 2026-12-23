#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Flavour ``bind``: which infra rows each agent's calls ride, and what this deployment does with it.

Infra rows are servers and endpoints named by what they are (a message-bus node, an A2A
server), never by an agent. A row's ``usage`` is its capability: ``connect``, a
server we can dial that serves agents; ``listen``, infrastructure that can host
agents we run (default ``connect``, as for every Application row). A Flavour
links agents to rows: ``spec.bind.agent_comm`` is the default chain, bottom
first, and ``spec.bind.agents.<id>`` gives one agent its own ``agent_comm``
chain, the ``usage`` this deployment makes of it (``connect``: reach it there;
``listen``: host it here), ``params`` that override a row's params for it, and
``llm`` / ``tools`` stacks that replace ``bind.llm`` / ``bind.tools`` for that
agent.
A row's string params may hold ``{agent}``, replaced by each agent's id, so one
row serves many agents. Each row of a chain is a layer: its ``protocol`` is the
layer plugin, its other fields are the layer's params. ctl reads no protocol
here: the plugin registry resolves every type, and the layer class says what it
needs.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra import by_name
from mas.ctl.infra.authorization import AuthorizationBindError, inline_authorizations, uses_issued
from mas.ctl.infra.identity import IdentityBindError, inline_identities
from mas.ctl.infra.issue import IssueError, issue_subjects
from mas.runtime.secrets import SecretRefError, prepare_manifest
from mas.runtime.secrets.ref import iter_secret_refs


class BindError(ValueError):
    """A Flavour ``bind`` that names a row it cannot use."""


# The fields of a row that say where its requests go or which program receives them.
_ENDPOINT_FIELDS = (
    *("url", "api_base", "endpoint", "uri", "host", "port", "identity", "command", "args", "cwd", "env"),
    *("verify_ssl", "ca_bundle", "follow_redirects", "transport", "proxy"),
)


def refuse_retarget(before: Any, after: Any, override: Any, *, where: str, error: type[Exception] = ValueError) -> None:
    """Refuse *override* moving a row (*before* → *after*) that holds SecretRefs unless it restates them.

    A Flavour ``bind`` override, a later infra row of the same id and a CLI ``--override`` all use it.
    """
    if not before or not any(iter_secret_refs(after)) or any(iter_secret_refs(override)):
        return
    for nest in ("", "proxy", "server"):
        old, new = (before, after) if not nest else (before.get(nest), after.get(nest))
        old, new = (old if isinstance(old, dict) else {}), (new if isinstance(new, dict) else {})
        for field in _ENDPOINT_FIELDS:
            if old.get(field) != new.get(field):
                name = f"{nest}.{field}" if nest else field
                raise error(
                    f"{where}: changes {name} of a row that holds SecretRef credentials; "
                    "restate the credentials in the same override"
                )


USAGES = ("connect", "listen")
DEFAULT_USAGE = ["connect"]


def _usage(raw: str | list[str]) -> list[str]:
    values = [raw] if isinstance(raw, str) else raw
    return [usage for usage in USAGES if usage in values]


def bound_chains(flavour_spec: dict[str, Any] | None) -> tuple[list[str], list[str], dict[str, dict[str, Any]]]:
    """The default row names of ``spec.bind.agent_comm``, the default usage, and each ``spec.bind.agents.<id>`` entry.

    The Flavour schema checks the shape of ``bind``. An entry is
    ``{agent_comm: [rows] | None, input: [rows] | None, usage: [..] | None, params: {row: {param: value}}}``.
    ``bind.llm`` / ``bind.tools`` and an agent's ``llm`` / ``tools`` stacks are read, and checked against the
    Stack rows, by :func:`bind_flavour`.
    """
    bind = (flavour_spec or {}).get("bind")
    if bind is None:
        return [], list(DEFAULT_USAGE), {}
    default = [name.strip() for name in bind.get("agent_comm") or []]
    default_usage = _usage(bind["usage"]) if "usage" in bind else list(DEFAULT_USAGE)
    entries: dict[str, dict[str, Any]] = {}
    for agent_id, entry in (bind.get("agents") or {}).items():
        entries[str(agent_id)] = {
            "agent_comm": [name.strip() for name in entry["agent_comm"]] if "agent_comm" in entry else None,
            "input": [name.strip() for name in entry["input"]] if "input" in entry else None,
            "usage": _usage(entry["usage"]) if "usage" in entry else None,
            "params": {str(row): dict(values) for row, values in (entry.get("params") or {}).items()},
            "harness_only": set(entry) == {"harness"},  # nothing to link: it may sit beside an agent-keyed row
        }
    return default, default_usage, entries


def _call_stacks(
    bind: dict[str, Any] | None, resolved: ResolvedInfra
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``bind.llm`` / ``bind.tools`` as ``{stack: NAME}`` naming a Stack infra row."""
    if bind is None:
        return [], []
    stacks = dict(resolved.stacks or {})
    return _optional_stack(bind, "llm", stacks, "bind.llm") or [], _optional_stack(
        bind, "tools", stacks, "bind.tools"
    ) or []


def _stack_steps(raw: Any, where: str, stacks: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    name = raw["stack"].strip()
    if name not in stacks:
        raise BindError(f"Flavour {where} names {name!r}, which is no Stack row")
    return [dict(step) for step in stacks[name]]


def _optional_stack(
    owner: dict[str, Any], key: str, stacks: dict[str, list[dict[str, Any]]], where: str
) -> list[dict[str, Any]] | None:
    if key not in owner or owner.get(key) is None:
        return None
    steps = _stack_steps(owner[key], where, stacks)
    if key == "tools":
        from mas.runtime.layers.compose import layer_id, layer_role

        bound = [str(layer_id(step)) for step in steps if layer_role(step) in {"transport", "protocol"}]
        if bound:
            raise BindError(f"Flavour {where}: {', '.join(bound)} belong on the tool-server row, not on a tool stack")
    return steps


def _replace_stack_prefix(
    pipeline: list[dict[str, Any]], default: list[dict[str, Any]], replacement: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    rest = pipeline[len(default) :] if default and pipeline[: len(default)] == default else pipeline
    return list(replacement) + rest


def apply_agent_call_stacks(resolved: ResolvedInfra, agent_id: str) -> ResolvedInfra:
    """*resolved* with that agent's ``bind.llm`` / ``bind.tools`` stack on the session pipelines.

    ``bind.llm`` is the default for every agent. ``bind.agents.<id>.llm`` replaces
    it for that agent, the way ``bind.agents.<id>.agent_comm`` replaces the
    default send chain. An empty *agent_id* keeps the session default.
    """
    if not agent_id:
        return resolved
    llm_steps = (resolved.agent_llm_pipelines or {}).get(agent_id)
    tool_steps = (resolved.agent_tool_pipelines or {}).get(agent_id)
    if llm_steps is None and tool_steps is None:
        return resolved
    updates: dict[str, Any] = {}
    default_llm = list(resolved.llm_stack or [])
    default_tools = list(resolved.tool_stack or [])
    if llm_steps is not None and resolved.llm_proxy:
        llm_proxy = dict(resolved.llm_proxy)
        llm_proxy["pipeline"] = _replace_stack_prefix(list(llm_proxy.get("pipeline") or []), default_llm, llm_steps)
        leaves = {name: dict(leaf) for name, leaf in (resolved.llm_proxies or {}).items()}
        for leaf in leaves.values():
            leaf["pipeline"] = _replace_stack_prefix(list(leaf.get("pipeline") or []), default_llm, llm_steps)
        updates["llm_proxy"] = llm_proxy
        updates["llm_proxies"] = leaves
    if tool_steps is not None:
        servers = {name: dict(server) for name, server in (resolved.tool_server_registry or {}).items()}
        for server in servers.values():
            server["pipeline"] = _replace_stack_prefix(list(server.get("pipeline") or []), default_tools, tool_steps)
        updates["tool_pipeline"] = _replace_stack_prefix(list(resolved.tool_pipeline or []), default_tools, tool_steps)
        updates["tool_server_registry"] = servers
    return dataclasses.replace(resolved, **updates)


def _named_side_rows(
    bind: dict[str, Any],
    key: str,
    *,
    rows: dict[str, Any],
) -> list[str]:
    """Row names of ``bind.events``; each name must exist as an Application row."""
    if key not in bind or bind.get(key) is None:
        return []
    names = [name.strip() for name in bind[key]]
    for name in names:
        if name not in rows:
            raise BindError(f"Flavour bind.{key} names {name!r}, which is no Application row")
    return names


def selected_hooks(resolved: ResolvedInfra, bind: dict[str, Any]) -> list[dict[str, Any]]:
    """The lifecycle hook rows a run uses: the ids of ``bind.hooks`` in that order, else every enabled row.

    A listed id must be a ``LifecycleHook`` row. A listed row that is disabled is skipped (``enabled: false`` wins).
    """
    rows = resolved.hooks or {}
    if bind.get("hooks") is None:
        return [dict(row) for row in rows.values() if row.get("enabled", True)]
    names = [str(name).strip() for name in bind["hooks"]]
    for name in names:
        if name not in rows:
            raise BindError(f"Flavour bind.hooks names {name!r}, which is no LifecycleHook row")
    return [dict(rows[name]) for name in names if rows[name].get("enabled", True)]


def flavour_spec_of(flavour: Any) -> dict[str, Any]:
    """The ``spec`` of a Flavour document, or the mapping itself when it already is one."""
    if not isinstance(flavour, dict):
        return {}
    spec = flavour.get("spec")
    return spec if isinstance(spec, dict) else flavour


def _protocol_parts(protocol: str, name: str) -> list[str]:
    """The layer ids one protocol string stands for, top first as written.

    A string that is already a registered plugin (name or shortcut) is not split: a tagged extra
    on the same plugin stays one layer. Otherwise ``top+...+bottom`` is the chain.
    """
    from mas.runtime.registry import get_registry

    registry = get_registry()
    if registry.entries_named(protocol, "agent_comm") or registry.entries_named(protocol, "layer"):
        return [protocol]
    parts = [part.strip() for part in protocol.split("+")]
    if not all(parts):
        raise BindError(f"Application {name!r}: protocol {protocol!r} has an empty part; write top+...+bottom")
    return parts


def _above_name(part: str) -> str:
    """The layer a part above the bottom names: id, shortcut, or a layer's ``plus_name``."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    for entry in registry.entries_named(part, "layer"):
        return str(entry.urn).rsplit(".", 1)[-1]
    for entry in registry.entries_of_type("layer"):
        if str((entry.attributes or {}).get("plus_name") or "") == part:
            return str(entry.urn).rsplit(".", 1)[-1]
    return part


def _owned_row_params(layer_id: str) -> tuple[str, ...]:
    """Keys of the plus-row that this layer above the bottom takes (``row_params`` on the plugin)."""
    from mas.runtime.registry import get_registry

    registry = get_registry()
    for entry in registry.entries_named(layer_id, "layer"):
        raw = (entry.attributes or {}).get("row_params") or ()
        return tuple(str(item) for item in raw)
    return ()


def _row_layers(name: str, rows: dict[str, Any], where: str) -> list[dict[str, Any]]:
    """The layers one row stands for, bottom first.

    ``protocol: top+bottom`` is two layers read top first, so the chain is ``[bottom, top]``. The row's other
    fields are the bottom layer's params, as for a one-layer row, except keys a layer above lists as
    ``row_params``. A part above the bottom names a layer.
    """
    from mas.ctl.infra.resolve import application_endpoint_usage

    row = rows.get(name)
    if row is None:
        raise BindError(f"Flavour {where} names {name!r}, which is no Application row")
    parts = _protocol_parts(row["protocol"].strip(), name)
    try:
        capability = sorted(application_endpoint_usage(row))
    except ValueError as exc:
        raise BindError(f"Application {name!r}: {exc}") from None
    params = {key: value for key, value in row.items() if key not in {"protocol", "usage"}}
    bottom_first = list(reversed(parts))
    names = [bottom_first[0], *(_above_name(part) for part in bottom_first[1:])]
    owned: dict[str, dict[str, Any]] = {}
    taken: set[str] = set()
    for layer in names[1:]:
        keys = _owned_row_params(layer)
        owned[layer] = {key: params[key] for key in keys if key in params}
        taken.update(owned[layer])
    bottom_params = {key: value for key, value in params.items() if key not in taken}
    return [
        {
            "row": name,
            "type": layer,
            "params": bottom_params if index == 0 else owned.get(layer, {}),
            "usage": capability,
        }
        for index, layer in enumerate(names)
    ]


_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
# An agent id fills {agent} as it is, so it may only hold characters that mean the same in a url path,
# a host label and a name part: letters, digits, '.', '_' and '-', and not dots alone ('.' and '..' are
# path segments a url normalizes away). Nothing is encoded.
SAFE_AGENT_ID = re.compile(r"^(?!\.+$)[A-Za-z0-9._-]+$")


def _refuse_unknown_params(overrides: dict[str, dict[str, Any]], chains: list[list[dict[str, Any]]], where: str):
    """Params are keyed by row: each must name a row of one of the agent's chains (agent_comm or input)."""
    unknown = sorted(set(overrides) - {layer["row"] for chain in chains for layer in chain})
    if unknown:
        raise BindError(f"Flavour {where}.params names {unknown[0]!r}, which is not a row of the agent's chain")


def _for_agent(chain: list[dict[str, Any]], agent_id: str, overrides: dict[str, dict[str, Any]], where: str):
    """``chain`` as ``agent_id`` rides it: the ``overrides`` keyed by its rows applied, then ``{agent}`` replaced."""
    overrides = {row: values for row, values in overrides.items() if row in {layer["row"] for layer in chain}}
    out: list[dict[str, Any]] = []
    for layer in chain:
        override = overrides.get(layer["row"], {})
        params = {**layer["params"], **override}
        label = f"Flavour {where}.params.{layer['row']}"
        refuse_retarget(layer["params"], params, override, where=label, error=BindError)
        resolved: dict[str, Any] = {}
        for key, value in params.items():
            if isinstance(value, str):
                for placeholder in _PLACEHOLDER.findall(value):
                    if placeholder != "agent":
                        raise BindError(
                            f"Application {layer['row']!r}: {key} holds {{{placeholder}}}; "
                            "the only placeholder is {agent}"
                        )
                if "{agent}" in value and not SAFE_AGENT_ID.match(agent_id):
                    raise BindError(
                        f"Application {layer['row']!r}: agent id {agent_id!r} cannot fill {{agent}} in {key}; "
                        "an id there holds only letters, digits, '.', '_' and '-', and not dots alone"
                    )
                value = value.replace("{agent}", agent_id)
            resolved[key] = value
        out.append({**layer, "params": resolved})
    if any(layer["params"] != raw["params"] for layer, raw in zip(out, chain, strict=True)):
        name = f"{'+'.join(layer['row'] for layer in chain)}@{agent_id}"
    else:
        name = "+".join(layer["row"] for layer in chain)
    for layer in out:
        layer["chain"] = name
    return out


def _planned_chains(
    wheres: dict[str, list[str]], rows: dict[str, Any], known: list[str]
) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    """Each named chain of the Flavour as layers, keyed by where it is named, and which of them are direct links.

    A chain is refused when it names an agent of the session, a row that is not a layer, a transport above
    the bottom, a first layer that is no transport, or ``listen`` on a bottom that only connects.
    """
    from mas.library.standard.lib.stack import StackError
    from mas.library.standard.lib.stack.handle import is_direct_link, layer_classes, listen_refusal

    raw: dict[str, list[dict[str, Any]]] = {}
    direct: set[str] = set()
    for where, names in wheres.items():
        if not names:
            continue
        for name in names:
            if name in known:
                raise BindError(
                    f"Application {name!r}: {where} names a row that is also an agent of this session; "
                    "name an infra row by the endpoint it is"
                )
        chain = [layer for name in names for layer in _row_layers(name, rows, where)]
        try:
            classes = layer_classes(chain)
        except StackError as exc:
            raise BindError(f"Flavour {where}: {exc}") from None
        if len(chain) == 1 and is_direct_link(classes[0]):
            # A one-row chain on a link that reaches one agent at its own url (the A2A SDK client)
            # is the released direct path: the agent-keyed row, not a stack.
            if where == "bind.agent_comm":
                raise BindError(
                    f"Flavour bind.agent_comm: {names[0]!r} is a link to one agent's own url; "
                    "link that agent with bind.agents.<id>.agent_comm instead"
                )
            raw[where] = chain
            direct.add(where)
            continue
        refusal = listen_refusal(classes)
        if refusal and "listen" in chain[0]["usage"]:
            raise BindError(f"Application {chain[0]['row']!r}: usage listen: {refusal}")
        raw[where] = chain
    return raw, direct


def _serves_without_address(row: dict[str, Any]) -> bool:
    """True when the row's protocol is an ``agent_expose`` plugin that declares ``addressless`` (its own pipes)."""
    from mas.runtime.registry import get_registry

    entries = get_registry().entries_named(str(row.get("protocol") or ""), "agent_expose")
    return any(entry.attributes.get("addressless") for entry in entries)


def _check_agent_keyed_row(agent_id: str, row: dict[str, Any], entries: dict[str, dict[str, Any]]) -> None:
    """Refuse an agent-keyed Application row (the released ``--connect`` / ``--listen`` path) that cannot be used."""
    if not str(row.get("url") or "").strip() and not _serves_without_address(row):
        raise BindError(f"Application {agent_id!r}: an agent-keyed row needs url, where the agent is reached")
    if agent_id in entries and not entries[agent_id].get("harness_only"):
        raise BindError(
            f"Application {agent_id!r} is an agent-keyed row, so bind.agents.{agent_id} cannot also link it; "
            "drop one of the two"
        )


def _check_agent_on_chain(agent_id: str, chain: list[dict[str, Any]], usage: list[str]) -> None:
    """Refuse a chain the agent cannot ride: a layer that cannot name the id, or a usage beyond a row's capability."""
    from mas.library.standard.lib.stack.handle import agent_id_refusal, layer_classes

    for layer, cls in zip(chain, layer_classes(chain), strict=True):
        reason = agent_id_refusal(cls, layer["params"], agent_id)
        if reason:
            raise BindError(
                f"Flavour bind: agent {agent_id!r} cannot ride row {layer['row']!r} (layer {layer['type']!r}): {reason}"
            )
    for layer in chain:
        missing = [mode for mode in usage if mode not in layer["usage"]]
        if missing:
            raise BindError(
                f"Flavour bind.agents.{agent_id}: usage {missing[0]} is not a capability of row "
                f"{layer['row']!r} (its usage is {layer['usage']})"
            )


def _refuse_shared_bottoms(agent_chains: dict[str, list[dict[str, Any]]]) -> None:
    """Refuse two different chains whose bottom row is the same endpoint with the same params."""
    bottoms: dict[str, str] = {}
    for agent_id, chain in agent_chains.items():
        bottom = json.dumps([chain[0]["type"], chain[0]["params"]], sort_keys=True, default=str)
        other = bottoms.get(bottom)
        if other is not None and other != chain[0]["chain"]:
            raise BindError(
                f"Flavour bind.agents.{agent_id}: its bottom row {chain[0]['row']!r} is also the bottom of another "
                "chain with the same params; an agent on both would join it twice, so give each chain its own "
                "bottom row"
            )
        bottoms[bottom] = chain[0]["chain"]


def _sandbox_row(raw: Any, sandboxes: dict[str, dict[str, Any]], where: str) -> str:
    """The name of the ``Sandbox`` infra row a Flavour ``bind.sandbox`` entry names, or ``""`` when it names none."""
    if raw is None:
        return ""
    if not isinstance(raw, str) or not raw.strip():
        raise BindError(f"Flavour {where} is the name of a Sandbox infra row, got {raw!r}")
    if raw not in sandboxes:
        raise BindError(f"Flavour {where} names {raw!r}, which is no Sandbox row")
    return raw


def _memory_rows(raw: Any, memories: dict[str, dict[str, Any]], where: str) -> dict[str, dict[str, Any]]:
    """The memory rows of a Flavour ``bind.memory`` (or ``bind.agents.<id>.memory``): name -> ``{url, secret, params}``.

    A row is an address (``sqlite:``, ``acme://host/spaces/ID``), an object with a ``url``, a ``secret`` (a
    SecretRef, never a value) and the backend's own settings, or ``{row: NAME}`` naming a ``Memory`` infra row that
    several Flavours share. The address carries no credential.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BindError(f"Flavour {where} maps a memory name to an address or a row, got {raw!r}")
    from mas.ctl.infra.memory_rows import parse_memory_row

    out: dict[str, dict[str, Any]] = {}
    for name, row in raw.items():
        field = f"Flavour {where}.{name}"
        if isinstance(row, dict) and "row" in row:
            extra = sorted(set(row) - {"row"})
            if extra:
                raise BindError(f"{field} names a Memory row, so it has no other setting (got {extra[0]!r})")
            if row["row"] not in memories:
                raise BindError(f"{field} names {row['row']!r}, which is no Memory infra row")
            out[str(name)] = dict(memories[row["row"]])
            continue
        try:
            out[str(name)] = parse_memory_row(row, field)
        except ValueError as exc:
            raise BindError(str(exc)) from None
    return out


def memory_bindings(
    resolved: ResolvedInfra, bind_map: Mapping[str, Any], agent_ids: Sequence[str]
) -> dict[str, dict[str, dict[str, Any]]]:
    """Agent -> memory name -> row, from ``bind.memory`` and ``bind.agents.<id>.memory`` (the agent's rows win)."""
    memories = dict(resolved.memories or {})
    bind_agents = bind_map.get("agents") or {}
    default = _memory_rows(bind_map.get("memory"), memories, "bind.memory")
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for agent_id in agent_ids:
        own = bind_agents.get(agent_id) if isinstance(bind_agents.get(agent_id), dict) else {}
        rows = {**default, **_memory_rows(own.get("memory"), memories, f"bind.agents.{agent_id}.memory")}
        if rows:
            out[agent_id] = rows
    return out


def bind_flavour(
    resolved: ResolvedInfra,
    flavour_spec: dict[str, Any] | None,
    *,
    agent_ids: list[str] | None = None,
    groups: Mapping[str, Sequence[str]] | None = None,
) -> ResolvedInfra:
    """``resolved`` with the Flavour's chains taken out of its Application rows and given to its agents.

    Every agent of ``agent_ids`` that has no agent-keyed Application row of its
    own (the released ``--connect`` / ``--listen`` rows) rides its chain:
    ``bind.agents.<id>.agent_comm``, else ``bind.agent_comm``; with neither it
    keeps the in-process link. Its usage is ``bind.agents.<id>.usage``, else
    ``bind.usage``, else ``connect``. ``listen`` is opt-in: an agent with no
    usage is reached, not hosted. Every layer of the chain must accept the agent id
    (``agent_id_refusal``) whether or not its row uses ``{agent}``. A row
    resolves to an ``agent_comm`` link, else a ``layer``
    (``resolve_layer_class``); a one-row agent chain whose row resolves to a direct link
    (``is_direct_link``: the A2A SDK client at a url) becomes that agent's
    released agent-keyed row. ``bind.identity`` and ``bind.authorize`` name an identity solution and who may call whom
    by agent or group name (``groups``); ``mas.ctl.infra.by_name`` expands them into plain rows.
    """
    try:  # a Flavour is read without the manifest checks: its params overrides are checked (and hydrated) here
        flavour_spec = prepare_manifest(flavour_spec or {}, source="Flavour")
    except SecretRefError as exc:
        raise BindError(str(exc)) from None
    default_names, default_usage, entries = bound_chains(flavour_spec)
    rows = dict(resolved.applications or {})
    bind_map = flavour_spec.get("bind") or {}
    _named_side_rows(bind_map, "events", rows=rows)
    llm_steps, tool_steps = _call_stacks(bind_map, resolved)
    known = list(agent_ids) if agent_ids is not None else list(entries)
    unknown = sorted(set(entries) - set(known))
    if unknown:
        raise BindError(f"Flavour bind.agents names {unknown[0]!r}, which is no agent of this session")
    wheres = {"bind.agent_comm": default_names}
    wheres.update({f"bind.agents.{a}.agent_comm": e["agent_comm"] for a, e in entries.items() if e["agent_comm"]})
    wheres.update({f"bind.agents.{a}.input": e["input"] for a, e in entries.items() if e["input"]})
    raw, direct = _planned_chains(wheres, rows, known)
    for chain in raw.values():
        for layer in chain:
            rows.pop(layer["row"], None)
    default = raw.get("bind.agent_comm", [])
    agent_chains: dict[str, list[dict[str, Any]]] = {}
    agent_usage: dict[str, list[str]] = {}
    agent_input: dict[str, list[dict[str, Any]]] = {}
    for agent_id in known:
        entry = entries.get(agent_id) or {}
        params = entry.get("params") or {}
        input_where = f"bind.agents.{agent_id}.input"
        where = f"bind.agents.{agent_id}.agent_comm"
        input_raw = raw.get(input_where, [])
        chain = raw.get(where) or default
        chains = [c for c in (input_raw, [] if agent_id in rows else chain) if c]
        if chains:
            _refuse_unknown_params(params, chains, f"bind.agents.{agent_id}")
        if input_raw:  # the user-input chain: the agent is only hosted on it, never dialled
            if input_where in direct:
                raise BindError(
                    f"Flavour {input_where}: {input_raw[0]['row']!r} is a link to one url, so it cannot host"
                )
            input_chain = _for_agent(input_raw, agent_id, params, f"bind.agents.{agent_id}")
            _check_agent_on_chain(agent_id, input_chain, ["listen"])
            agent_input[agent_id] = input_chain
        usage = entry.get("usage") or list(default_usage)
        if agent_id in rows:
            _check_agent_keyed_row(agent_id, rows[agent_id], entries)
            continue  # the released direct path, untouched
        if not chain:
            if entry.get("usage") and input_raw:
                raise BindError(
                    f"Flavour bind.agents.{agent_id}.usage applies to agent_comm, and this agent has none; "
                    "the input chain is always listened on"
                )
            if not input_raw and (entry.get("usage") or params):
                raise BindError(f"Flavour bind.agents.{agent_id} has usage or params but no chain: set agent_comm")
            continue
        chain = _for_agent(chain, agent_id, params, f"bind.agents.{agent_id}")
        _check_agent_on_chain(agent_id, chain, usage)
        if where in direct:
            link = chain[0]
            if not str(link["params"].get("url") or "").strip():
                raise BindError(f"Application {link['row']!r}: {where} reaches the agent at this row, so it needs url")
            rows[agent_id] = {"protocol": link["type"], **link["params"], "usage": usage}
            continue
        agent_chains[agent_id] = chain
        agent_usage[agent_id] = usage
    _refuse_shared_bottoms({**agent_chains, **{f"{a}.input": c for a, c in agent_input.items()}})
    if (flavour_spec or {}).get("require_usage"):
        missing = [
            agent_id
            for agent_id in known
            if agent_id not in rows and agent_id not in agent_chains and agent_id not in agent_input
        ]
        if missing:
            raise BindError(f"require_usage: agent {missing[0]!r} has no bind chain or agent-keyed Application row")
    stacks = dict(resolved.stacks or {})
    bind_agents = bind_map.get("agents") or {}
    agent_llm: dict[str, list[dict[str, Any]]] = {}
    agent_tools: dict[str, list[dict[str, Any]]] = {}
    for agent_id in known:
        raw_entry = bind_agents.get(agent_id) or {}
        llm = _optional_stack(raw_entry, "llm", stacks, f"bind.agents.{agent_id}.llm")
        tools = _optional_stack(raw_entry, "tools", stacks, f"bind.agents.{agent_id}.tools")
        if llm is None:
            llm = llm_steps
        if tools is None:
            tools = tool_steps
        if llm:
            agent_llm[agent_id] = llm
        if tools:
            agent_tools[agent_id] = tools
    sandboxes = dict(resolved.sandboxes or {})
    default_sandbox = _sandbox_row(bind_map.get("sandbox"), sandboxes, "bind.sandbox")
    agent_sandbox: dict[str, str] = {}
    for agent_id in known:
        raw_entry = bind_agents.get(agent_id) if isinstance(bind_agents.get(agent_id), dict) else {}
        own = _sandbox_row(raw_entry.get("sandbox"), sandboxes, f"bind.agents.{agent_id}.sandbox")
        if own or default_sandbox:
            agent_sandbox[agent_id] = own or default_sandbox
    agent_memory = memory_bindings(resolved, bind_map, known)
    endpoints = dict(resolved.applications or {})
    agent_harness: dict[str, str] = {}
    for agent_id in known:
        raw_entry = bind_agents.get(agent_id) if isinstance(bind_agents.get(agent_id), dict) else {}
        if raw_entry.get("harness") is not None:
            name = str(raw_entry["harness"]).strip()
            if name not in endpoints:
                raise BindError(
                    f"Flavour bind.agents.{agent_id}.harness names {name!r}, which is no Application endpoint "
                    "(a managed service comes in a later stage)"
                )
            agent_harness[agent_id] = name
    updates: dict[str, Any] = {
        "agent_memory": agent_memory,
        "agent_sandbox": agent_sandbox,
        "agent_harness": agent_harness,
        "applications": rows,
        "active_hooks": selected_hooks(resolved, bind_map),
        "agent_chains": agent_chains,
        "agent_usage": agent_usage,
        "agent_input_chains": agent_input,
        "llm_stack": list(llm_steps),
        "tool_stack": list(tool_steps),
        "agent_llm_pipelines": agent_llm,
        "agent_tool_pipelines": agent_tools,
    }
    # Binding twice replaces the stack it put on the first time; it never stacks a second copy.
    previous_llm = list(resolved.llm_stack or [])
    previous_tools = list(resolved.tool_stack or [])
    if (llm_steps or previous_llm) and resolved.llm_proxy:  # no endpoint, no pipeline to put the stack on
        llm_proxy = dict(resolved.llm_proxy)
        llm_proxy["pipeline"] = _replace_stack_prefix(list(llm_proxy.get("pipeline") or []), previous_llm, llm_steps)
        leaves = {name: dict(leaf) for name, leaf in (resolved.llm_proxies or {}).items()}
        for leaf in leaves.values():
            leaf["pipeline"] = _replace_stack_prefix(list(leaf.get("pipeline") or []), previous_llm, llm_steps)
        updates["llm_proxy"] = llm_proxy
        updates["llm_proxies"] = leaves
    if tool_steps or previous_tools:
        servers = {name: dict(server) for name, server in (resolved.tool_server_registry or {}).items()}
        for server in servers.values():
            server["pipeline"] = _replace_stack_prefix(list(server.get("pipeline") or []), previous_tools, tool_steps)
        updates["tool_pipeline"] = _replace_stack_prefix(list(resolved.tool_pipeline or []), previous_tools, tool_steps)
        updates["tool_server_registry"] = servers
    bound = dataclasses.replace(resolved, **updates)
    try:
        named = by_name.plan(bind_map, known, groups)
        if named is not None:
            by_name.check_scheme(named.scheme)
            bound = by_name.apply(bound, named)
        check_chain_order(bound)  # after the by-name step: it puts the identity layer on each chain
        bound = inline_identities(bound) or bound
        from mas.ctl.secrets.per_agent import ensure, with_generator

        ensure(
            bound.per_agent_secrets,
            with_generator(by_name.KEY_BASE, by_name.key_generator(named.scheme)) if named else None,
        )
        if uses_issued(bound):
            bound = dataclasses.replace(bound, issued=issue_subjects(bound))
        if named is not None:
            bound = by_name.fill_policies(bound, named, issue_subjects(bound, record=by_name.RECORD))
        return inline_authorizations(bound) or bound
    except (IdentityBindError, AuthorizationBindError, IssueError, by_name.ByNameError) as exc:
        raise BindError(str(exc)) from None


def check_chain_order(resolved: ResolvedInfra) -> None:
    """Refuse a bound chain where a layer's declared ``requires_below`` is not met: one line naming layer and fix."""
    from mas.library.standard.lib.stack import StackError
    from mas.library.standard.lib.stack.handle import check_order, layer_classes

    chains = {
        **(resolved.agent_chains or {}),
        **{f"{a}.input": c for a, c in (resolved.agent_input_chains or {}).items()},
    }
    for agent, chain in chains.items():
        try:
            check_order(
                [{k: layer[k] for k in ("type", "priority") if k in layer} for layer in chain], layer_classes(chain)
            )
        except StackError as exc:
            raise BindError(f"Flavour bind: the chain of agent {agent!r}: {exc}") from None


def chain_advice(resolved: ResolvedInfra | None) -> list[str]:
    """Advice lines (never errors) for the bound chains: a layer works without something it recommends."""
    from mas.library.standard.lib.stack import StackError
    from mas.library.standard.lib.stack.handle import advise, layer_classes

    out: list[str] = []
    for agent, chain in sorted((resolved.agent_chains if resolved else {}).items()):
        try:
            lines = advise(
                [{k: layer[k] for k in ("type", "priority") if k in layer} for layer in chain], layer_classes(chain)
            )
        except StackError:
            continue
        out.extend(f"agent {agent!r}: {line}" for line in lines)
    return out


def _rekey_bind_agents(agents: dict[str, Any], groups: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """Copy ``bind.agents.<group>`` onto each copy. A key that is already a copy wins."""
    out: dict[str, Any] = {}
    source: dict[str, str] = {}
    for key, value in agents.items():
        members = groups.get(str(key))
        if not members:
            continue
        for member in members:
            if str(member) in agents:
                continue
            if str(member) in out and out[str(member)] != value:
                raise BindError(
                    f"bind.agents.{source[str(member)]} and bind.agents.{key} both set {member!r} with different "
                    f"values; add bind.agents.{member} to decide"
                )
            out[str(member)] = deepcopy(value)
            source[str(member)] = str(key)
    for key, value in agents.items():
        if str(key) not in groups:
            out[str(key)] = deepcopy(value)
    return out


def _flavour_with_group_bind(spec: dict[str, Any], groups: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    bind = spec.get("bind") if isinstance(spec, dict) else None
    agents = bind.get("agents") if isinstance(bind, dict) else None
    if not isinstance(agents, dict) or not agents:
        return spec
    rekeyed = _rekey_bind_agents(agents, groups)
    return {**spec, "bind": {**bind, "agents": rekeyed}}


def bind_session(
    resolved: ResolvedInfra | None,
    flavour: Any,
    *,
    agent_ids: list[str],
    groups: Mapping[str, Sequence[str]] | None = None,
) -> ResolvedInfra:
    """Apply a Flavour (a document or its ``spec``) to a session's infra: the one call every entry point makes."""
    spec = flavour_spec_of(flavour)
    if groups:
        spec = _flavour_with_group_bind(spec, groups)
    return bind_flavour(resolved or ResolvedInfra(), spec, agent_ids=agent_ids, groups=groups)
