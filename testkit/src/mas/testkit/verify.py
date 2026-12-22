#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl verify``: what is guaranteed about a spec, from the certificates of its plugins and the contract catalogue.

Each plugin a spec names is looked up by kind, name and params. The catalogue says which properties its kind must
have; a valid certificate says which invariants hold. Each property is then ``guaranteed``, ``violated``,
``not_checked`` (an invariant was skipped) or a ``gap`` (no invariant checks it). A plugin with no valid certificate,
or of a kind with no contract, guarantees nothing, and the report says what to run or write. Properties of the spec
as a whole are checked here: every need met, one design pattern, no ring of agents that wait for each other, every peer
and tool a plugin names declared, and every layer of the infra pipeline registered, well formed and certified. The ones
nothing checks are listed as gaps.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from mas.testkit import catalog, certify, rating, transport, whole_mas


def _dig(spec: dict, path: str) -> Any:
    for part in path.split("."):
        spec = spec.get(part) if isinstance(spec, dict) else None
    return spec


def _binding(raw: Any) -> tuple[str, dict, str | None]:
    """``(name, params, ref)`` of one slot entry: ``name``, ``{type, ref, params}`` or ``{name: params}``."""
    if isinstance(raw, str):
        return raw.strip(), {}, None
    if isinstance(raw, dict) and ("type" in raw or "ref" in raw):
        return str(raw.get("type") or ""), dict(raw.get("params") or {}), raw.get("ref")
    if isinstance(raw, dict) and len(raw) == 1:
        ((name, params),) = raw.items()
        return str(name), dict(params) if isinstance(params, dict) else {}, None
    return "", {}, None


def plugins_of(spec: dict) -> list[dict]:
    """Every plugin an agent spec names in a slot of a kind with a contract: slot, kind, name, params and the ref."""
    out = []
    for path, kind, shape in [*catalog.slots(), *catalog.uncovered_slots()]:
        raw = _dig(spec, path)
        if raw in (None, "", [], {}):
            continue
        for item in raw if shape == "many" and isinstance(raw, list) else [raw]:
            name, params, ref = _binding(item)
            if name or ref:
                out.append({"slot": path, "kind": kind, "name": name, "params": params, "ref": ref})
    return out


def check_plugin(entry: dict, *, run: bool) -> dict:
    """The entry with its ``state`` and the properties of its kind against its certificate.

    State: ``certified`` (a valid certificate in which nothing fails), ``violated``, ``stale``, ``invalid``, ``missing``
    or ``unloadable``."""
    target = entry["ref"] or entry["name"]
    out = {**entry, "custom": bool(entry["ref"])}
    if entry["kind"] not in catalog.kinds():
        out.update(state="no_contract", why=catalog.uncovered()[entry["kind"]]["reason"])
        return out
    try:
        state, cert, changed = certify.lookup(entry["kind"], target, entry["params"], custom=out["custom"])
        if state != "valid" and run:
            cert = certify.issue(entry["kind"], target, entry["params"], custom=out["custom"])
            state, changed = "valid", []
    except (SystemExit, Exception) as exc:  # noqa: BLE001  (a plugin that cannot be loaded is a finding, not a crash)
        out.update(state="unloadable", why=str(exc) or type(exc).__name__)
        return out
    if state != "valid":
        why = {
            "missing": "no certificate: run it with --run",
            "stale": f"{', '.join(changed)} changed since it was checked: run it with --run",
            "invalid": "the certificate is not one, or was edited: run it with --run",
        }[state]
        out.update(state=state, why=why)
        return out
    assert cert is not None
    verdicts = {i["id"]: (i["verdict"], i["detail"]) for i in cert["invariants"]}
    props = catalog.evaluate(entry["kind"], verdicts, cert.get("outside_contract", []))
    failed = [p for p in props if p["state"] == "violated"]
    out.update(
        state="violated" if failed else "certified",
        certificate=cert["id"],
        issued=cert["issued"],
        subject=cert["subject"],
        summary=cert["summary"],
        properties=props,
        rating=rating.rate(props),
        verdicts={i: v for i, (v, _) in verdicts.items()},
        outside=sorted(cert.get("outside_contract") or {}),
    )
    return out


# ---- properties of the spec as a whole ---------------------------------------------------------------------------

FIXED_ORDER = ("deterministic_", "state_machine", "moderated_rounds")  # patterns that delegate whatever the model says
WAITING = {"task", "ask"}  # the intents whose sender waits for an answer
AGENT_KEYS = {"agents", "order", "confirmers", "decider", "peers", "agent", "targets"}  # pattern params naming agents
TOOL_KEYS = {"tool", "record_tool"}  # pattern params naming a tool
SYSTEM_TOOLS = {"request_human_input", "inform_user", "create_subagent", "send", "list_addresses", "reply"}


def _agent_spec(item: dict) -> dict:
    spec = item.get("spec") if isinstance(item, dict) else None
    return spec if isinstance(spec, dict) else {}


def peers_of(spec: dict) -> dict[str, bool]:
    """``{peer id: enabled}`` of ``spec.communication.peers`` (ids or ``{id, enabled, delegate}``)."""
    raw = _dig(spec, "communication.peers")
    out: dict[str, bool] = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str) and item.strip():
            out[item.strip()] = True
        elif isinstance(item, dict) and str(item.get("id") or "").strip():
            out[str(item["id"]).strip()] = item.get("enabled") is not False
    return out


def _pattern(spec: dict) -> tuple[str, dict]:
    raw = spec.get("design_pattern")
    if isinstance(raw, str):
        return raw.strip(), {}
    if isinstance(raw, dict):
        params = raw.get("params") if isinstance(raw.get("params"), dict) else raw.get("config")
        return str(raw.get("type") or raw.get("ref") or "").strip(), params if isinstance(params, dict) else {}
    return "react", {}


def _entry(raw: Any) -> tuple[str, dict]:
    """``(name, params)`` of a send API entry: a name, ``{type, ...params}`` or ``{name: params}``."""
    name, params, _ = _binding(raw)
    if isinstance(raw, dict) and "type" in raw:
        params = {**{k: v for k, v in raw.items() if k not in ("type", "ref", "params")}, **params}
    return name, params


def _send_waits(spec: dict) -> bool:
    """True when the agent can send something it waits an answer for: a task or an ask."""
    style = str(_dig(spec, "behavior.delegation_style") or "typed").strip().lower()
    api = _dig(spec, "communication.send_api")
    entries = api if isinstance(api, list) and api else None
    if entries is None:
        return style != "none"  # no send API: the default one offers delegate_to_<peer> unless that is switched off
    for raw in entries:
        name, params = _entry(raw)
        if name in ("roster", "reply"):
            continue
        if name == "send":
            intents = params.get("intents") or ["task", "inform", "publish"]
            if WAITING & set(map(str, intents)):
                return True
        elif name == "send_to":
            if str(params.get("intent") or "task") in WAITING:
                return True
        elif style != "none":  # delegate_to, or a send API this check does not know: it may wait
            return True
    return False


def waits_on(spec: dict) -> set[str]:
    """The enabled peers an agent may send a task to and then wait for: where a wait can start."""
    name, _ = _pattern(spec)
    waits = name.startswith(FIXED_ORDER) or _send_waits(spec)
    return {peer for peer, enabled in peers_of(spec).items() if enabled} if waits else set()


def _cycle(graph: dict[str, set[str]], start: str) -> list[str] | None:
    """A path ``start -> ... -> start`` along the edges of ``graph``, or ``None``."""
    stack = [(start, [start])]
    seen: set[str] = set()
    while stack:
        node, path = stack.pop()
        for nxt in sorted(graph.get(node, ())):
            if nxt == start:
                return [*path, start]
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, [*path, nxt]))
    return None


def no_deadlock(agent_id: str, specs: dict[str, dict]) -> dict:
    """Agents that wait for each other in a ring wait for ever: a task sent to a busy agent queues behind its turn, and
    a turn that waits for an answer is not over. The graph has an edge A to B when A may send B a task and wait for
    the answer (``waits_on``); an agent on a ring of such edges is a violation. A peer whose spec was not given may
    close a ring that cannot be seen: not checked."""
    graph = {name: waits_on(spec) for name, spec in specs.items()}
    ring = _cycle(graph, agent_id) if agent_id in graph else None
    if ring:
        return {"state": "violated", "why": "agents wait for each other: " + " -> ".join(ring)}
    unseen = sorted({peer for peers in graph.values() for peer in peers} - set(specs))
    if agent_id in graph and unseen:
        return {
            "state": "not_checked",
            "why": f"no ring among the {len(specs)} agent(s) given; the spec of {', '.join(unseen)} was not given",
        }
    return {"state": "guaranteed", "why": f"no ring of waiting agents among the {len(specs)} agent(s) given"}


def _walk(value: Any, keys: set[str]) -> list[str]:
    """The strings found under the given keys of a nested pattern parameter block."""
    out: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys:
                out += [str(x) for x in (item if isinstance(item, list) else [item]) if isinstance(x, str)]
            out += _walk(item, keys)
    elif isinstance(value, list):
        for item in value:
            out += _walk(item, keys)
    return out


def _tool_names(spec: dict) -> tuple[set[str], bool]:
    """``(names the spec declares for sure, whether some tools are declared by files this check does not read)``."""
    names: set[str] = set(SYSTEM_TOOLS)
    opaque = False
    for item in spec.get("tools") or []:
        if isinstance(item, str):
            names.add(item.strip())
        elif isinstance(item, dict) and item.get("class_name"):
            names.add(str(item["class_name"]))
            opaque = True
        else:
            opaque = True
    for item in spec.get("system_plugins") or []:
        opaque = opaque or bool(item)
    return names, opaque


def capability_closure(spec: dict) -> dict:
    """Every peer and tool a plugin of the spec names is declared in the spec.

    The plugins that name them are the design pattern (its ``agents``, ``order``, ``decider``, ``tool`` ... at any
    depth) and the send API (the literal peers it offers). A peer is declared in ``communication.peers`` (a name with
    ``*`` is a pattern, and a group of ``communication.groups`` is an address too). A tool is declared in ``tools``; a
    tool a file declares (a manifest ref, a class) or a system plugin gives is not read here, so a name that is not in
    the plain ones is then not checked rather than refused."""
    peers = set(peers_of(spec))
    groups = (
        set(_dig(spec, "communication.groups") or {}) if isinstance(_dig(spec, "communication.groups"), dict) else set()
    )
    _, params = _pattern(spec)
    named = _walk(params, AGENT_KEYS)
    api = _dig(spec, "communication.send_api")
    for raw in api if isinstance(api, list) else []:
        _, entry = _entry(raw)
        named += [x for x in entry.get("peers") or [] if isinstance(x, str)]
    outside = sorted({x for x in named if "*" not in x and "?" not in x and x not in peers | groups | {"user"}})
    tools, opaque = _tool_names(spec)
    used = set(_walk(params, TOOL_KEYS))
    unknown = sorted(used - tools)
    if outside or (unknown and not opaque):
        what = [f"peer {x} is not declared in communication.peers" for x in outside]
        what += [f"tool {x} is not declared in tools" for x in unknown] if not opaque else []
        return {"state": "violated", "why": "; ".join(what)}
    if unknown:
        return {
            "state": "not_checked",
            "why": f"tool {', '.join(unknown)}: tools declared by a file or a system plugin are not read here",
        }
    return {"state": "guaranteed", "why": f"{len(set(named))} peer name(s) and {len(used)} tool name(s) checked"}


def infra_steps(infra: Any) -> list[dict]:
    """The pipeline steps an infra gives: a list of steps, or of manifests (``InfraMiddleware``, ``LLMProxy`` with a
    ``pipeline``, a ``Stack``'s ``layers``, an ``InfraBundle``'s ``entries``) or one manifest."""
    items = infra if isinstance(infra, list) else [infra] if infra else []
    out: list[dict] = []
    for item in items:
        if isinstance(item, str):
            out.append({"layer": item})
        elif not isinstance(item, dict):
            continue
        elif "apiVersion" not in item and "kind" not in item:
            out.append(item)
        else:
            spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
            kind = str(item.get("kind") or "")
            if kind == "InfraMiddleware" and spec.get("layer"):
                out.append(dict(spec))
            out += infra_steps(list(spec.get("pipeline") or []))
            out += infra_steps(list(spec.get("layers") or []))
            for entry in spec.get("entries") or []:
                out += infra_steps(list(entry.get("pipeline") or [])) if isinstance(entry, dict) else []
    return out


def infra_layers(infra: Any, *, run: bool) -> dict:
    """Every layer an infra puts on a call is registered, well formed, and certified.

    Each step is read as the pipeline reads it (``mas.runtime.layers.compose``): a layer name, ``for``, ``per`` and
    ``priority``. A step that does not read, a layer that is not registered or does not load, a ``for`` the layer does
    not declare, and more than one shared cache are violations; a wrap layer must hold a certificate of the call layer
    kit, and an identity layer one of the scheme it names. A transport or protocol layer is read for its registration
    only; a layer with no contract is not checked."""
    if infra in (None, "", [], {}):
        return {"state": "not_checked", "why": "no infra was given to verify (pass `infra`: the manifests or steps)"}
    compose = importlib.import_module("mas.runtime.layers.compose")

    steps, problems, unknown, certs = infra_steps(infra), [], [], []
    shared_cache = 0
    for raw in steps:
        try:
            name = compose.layer_id(raw)
            step = compose.stamp_layer_step(raw)
        except (ValueError, TypeError) as exc:
            problems.append(str(exc))
            continue
        if not name:
            problems.append("a step names no layer")
            continue
        try:
            cls = compose.require_layer_class(name)
        except compose.LayerLoadError as exc:
            problems.append(str(exc))
            continue
        declared = tuple(getattr(cls, "call_kinds", ()) or ())
        if declared and not set(step["for"]) <= set(declared):
            problems.append(f"layer {name} is for {', '.join(declared)}, not for {', '.join(step['for'])}")
        if compose.is_cache_layer(step) and compose.is_shared_layer(step) and compose.step_enabled(step):
            shared_cache += 1
        if compose.layer_role(step) != "wrap" and name != "identity":
            continue
        from mas.runtime.registry import get_registry

        hits = get_registry().entries_named(name, "layer")
        shortcuts = {str(x).lower() for x in (hits[0].shortcuts if hits else [])} | {name}
        known = [n for n in certify.registered("call_layer") if n in shortcuts]
        if name == "identity":
            scheme = str((step.get("params") or {}).get("scheme") or "")
            entry = {"kind": "identity_scheme", "name": scheme, "params": {}, "ref": None, "slot": "infra"}
            certs.append((f"identity scheme {scheme}", check_plugin(entry, run=run) if scheme else None))
        elif known:
            entry = {"kind": "call_layer", "name": known[0], "params": {}, "ref": None, "slot": "infra"}
            certs.append((f"layer {known[0]}", check_plugin(entry, run=run)))
        else:
            unknown.append(name)
    if shared_cache > 1:
        problems.append(f"{shared_cache} shared cache layers: extra copies share one file and overwrite keys")
    bad = [
        f"{who} {c['state']}" + (f": {c.get('why', '')}" if c.get("why") else "")
        for who, c in certs
        if c and c["state"] != "certified"
    ]
    if problems or any(c and c["state"] == "violated" for _, c in certs):
        return {"state": "violated", "why": "; ".join([*problems, *bad])}
    if bad or unknown:
        why = bad + ([f"no contract for layer {', '.join(sorted(set(unknown)))}"] if unknown else [])
        return {"state": "not_checked", "why": "; ".join(why)}
    return {"state": "guaranteed", "why": f"{len(steps)} step(s): registered, well formed, certified"}


def spec_properties(
    agent: dict, *, agent_id: str = "", specs: dict[str, dict] | None = None, infra: Any = None, run: bool = False
) -> list[dict]:
    """The spec-level properties of the catalogue for one agent: checked here, or listed as gaps."""
    out = []
    names = [p for p in agent["plugins"] if p["kind"] == "design_pattern"]
    for prop in catalog.load().get("spec_properties") or []:
        row = {
            "id": prop["id"],
            "statement": prop.get("statement", ""),
            "class": prop["class"],
            "tier": prop["tier"],
            "severity": prop["severity"],
        }
        if prop.get("check") is None:
            out.append({**row, "state": "gap", "why": prop["gap"], "gap_kind": prop.get("gap_kind", "open")})
        elif prop["id"] == "no_deadlock_across_agents":
            out.append({**row, **no_deadlock(agent_id, specs if specs is not None else {})})
        elif prop["id"] == "capability_closure":
            out.append({**row, **capability_closure((specs or {}).get(agent_id, {}))})
        elif prop["id"] == "infra_layers_checked":
            out.append({**row, **infra_layers(infra, run=run)})
        elif prop["id"] == "needs_met":
            out.append(
                {**row, "state": "violated" if agent["findings"] else "guaranteed", "why": "; ".join(agent["findings"])}
            )
        elif prop["id"] == "one_pattern":
            out.append(
                {
                    **row,
                    "state": "guaranteed" if len(names) <= 1 else "violated",
                    "why": f"{len(names)} design patterns",
                }
            )
        else:
            out.append({**row, "state": "gap", "why": "the catalogue names a check verify does not have"})
    return out


def _whole_row(row: dict, prop: dict, whole: dict | None, data: dict) -> dict:
    """A property of the whole team: not checked unless ``--mas`` ran its checks (then the typed result of the check),
    with the assumptions its guarantee rests on."""
    assumes = [{"id": a, "level": data["assumptions"][a]["level"]} for a in prop.get("assumes") or []]
    got = {r["id"]: r for r in (whole or {}).get("rows", [])}
    mine = [got[i] for i in prop["whole_mas"] if i in got]
    if not mine:
        why = "a property of the whole team: `mas-ctl verify --mas` checks it (off by default)"
        return {
            **row,
            "state": "not_checked",
            "why": why,
            "path": [],
            "assumes": assumes,
            "whole_mas": prop["whole_mas"],
        }
    worst = max(mine, key=lambda r: whole_mas.STATES.index(r["state"]))
    state = {"proven": "guaranteed", "bounded": "bounded", "unproven": "not_checked", "violated": "violated"}[
        worst["state"]
    ]
    return {
        **row,
        "state": state,
        "why": worst["why"],
        "path": [],
        "assumes": assumes,
        "whole_mas": prop["whole_mas"],
        "checked": worst["state"],
        "bounds": worst["bounds"],
    }


def mas_properties(agent: dict, whole: dict | None = None) -> list[dict]:
    """The properties of a whole machine or MAS of ``mas_properties.yaml`` for one agent.

    Each names, per kind of plugin on its path, the invariants it needs. It is ``guaranteed`` only when at least one
    plugin of the spec is on its path and every such plugin (a machine of the agent counts for ``machine_conformance``)
    has a valid certificate in which each needed invariant holds; ``violated`` when one fails; ``not_checked`` when a
    plugin on the path has no valid certificate or an invariant was skipped; ``off_path`` when no plugin of the spec
    is on it (only the kernel's defaults are: nothing is claimed); ``gap`` when no invariant covers it, with the
    reason. Each row says which kernel assumptions it rests on and how they are known. A property of the whole team
    (``whole_mas``) is read from ``whole``, the report of :func:`whole_report` (``not_checked`` without ``--mas``)."""
    data = catalog.mas_map()
    mach = agent.get("machines") or {"parts": []}
    out = []
    for pid, prop in data["properties"].items():
        needs = prop.get("needs") or []
        row: dict[str, Any] = {"id": pid, "level": prop["level"], "statement": prop["statement"]}
        if prop.get("whole_mas"):
            out.append(_whole_row(row, prop, whole, data))
            continue
        if not needs:
            out.append({**row, "state": "gap", "why": prop["gap"], "gap_kind": prop["gap_kind"], "path": []})
            continue
        bad: list[str] = []
        unknown: list[str] = []
        path: list[str] = []
        for need in needs:
            if need["kind"] == "machine_conformance":
                members = [(f"machine {m['name']}", m) for m in mach["parts"]]
            else:
                members = [
                    (f"{p['kind']} {p['name'] or p['ref']}", p) for p in agent["plugins"] if p["kind"] == need["kind"]
                ]
            for who, member in members:
                path.append(who)
                if "verdicts" not in member:
                    unknown.append(f"{who}: {member.get('why') or member['state']}")
                    continue
                for inv in need["invariants"]:
                    if inv in member["outside"]:
                        continue  # not in this plugin's contract
                    verdict = member["verdicts"].get(inv, "missing")
                    if verdict in ("fail", "error"):
                        bad.append(f"{who}: {inv} fails")
                    elif verdict != "ok":
                        unknown.append(f"{who}: {inv} {verdict}")
        together = _composed(prop, mach, path, bad, unknown)
        used = sorted({n["assumes"] for n in needs})
        row |= {
            "path": path,
            "invariants": sorted({i for n in needs for i in n["invariants"]}),
            "assumes": [{"id": a, "level": data["assumptions"][a]["level"]} for a in used],
            **({"composed": together} if together else {}),
        }
        if bad:
            out.append({**row, "state": "violated", "why": "; ".join(bad)})
        elif unknown:
            out.append({**row, "state": "not_checked", "why": "; ".join(unknown)})
        elif not path:
            out.append({**row, "state": "off_path", "why": "no plugin of this spec is on its path"})
        else:
            out.append({**row, "state": "guaranteed", "why": f"{len(path)} plugin(s) on its path"})
    return out


def _composed(prop: dict, mach: dict, path: list[str], bad: list[str], unknown: list[str]) -> dict[str, str]:
    """The properties a table carries (``machine_properties``) on the machines of the agent run together: ``bad`` and
    ``unknown`` take what fails or was not walked to its end. Only the machines the agent brings count."""
    seen: dict[str, str] = {}
    for item in prop.get("machine_properties") or []:
        machine = item.split(".", 1)[0]
        for group in mach.get("composed") or []:
            if machine not in group["machines"]:
                continue
            verdict = group["properties"].get(item, "not_checked: it is not a property of the machine the agent brings")
            seen[item] = verdict
            where = f"composition of {', '.join(group['machines'])}"
            if where not in path:
                path.append(where)
            if verdict.startswith("fails"):
                bad.append(f"{where}: {item} {verdict}")
            elif verdict != "holds":
                unknown.append(f"{where}: {item} {verdict}")
    return seen


def composition(agent: dict) -> dict:
    """What the agent guarantees as a whole, by class of property, from the properties of the plugins it names.

    A property composes when the catalogue says that holding in each plugin alone makes it hold for the agent. A class
    is ``guaranteed`` when every composing property of that class is guaranteed in every plugin and no plugin or slot
    is unknown; ``partial`` when some are; ``none`` when none is. The properties that do not compose are listed apart:
    holding in each plugin is not enough for them, and a check of the spec as a whole is needed."""
    unknown = [
        f"{p['kind']} {p['name'] or p['ref']}: {p.get('why', p['state'])}"
        for p in agent["plugins"]
        if "properties" not in p
    ]
    classes: dict[str, dict] = {}
    apart: list[str] = []
    for plugin in agent["plugins"]:
        for prop in plugin.get("properties", []):
            who = f"{plugin['kind']}.{prop['id']}"
            if not prop["composes"]:
                apart.append(who)
                continue
            row = classes.setdefault(prop["class"], {"guaranteed": 0, "total": 0, "open": []})
            row["total"] += 1
            if prop["state"] == "guaranteed":
                row["guaranteed"] += 1
            else:
                row["open"].append(f"{who} ({prop['state'].replace('_', ' ')})")
    for row in classes.values():
        full = row["guaranteed"] == row["total"] and not unknown
        row["state"] = "guaranteed" if full else "partial" if row["guaranteed"] else "none"
    return {"classes": classes, "not_composing": apart, "unknown_plugins": unknown}


def machines(agent: dict, *, run: bool, keys: Any = None) -> dict:
    """The Mealy machines the plugins of this agent bring, each with its certificate, and how they plug together.

    ``state`` is the worst state of a machine (``violated`` fails the spec); ``links`` are the wires of the coupling
    (``mas.runtime.machines.specs.couplings.host``) among the machines that are present, and ``problems`` what the
    coupling, a machine or a ``machine.yaml`` a plugin ships gets wrong against the rules of a machine spec."""
    from mas.runtime.machines.coupling import load_coupling

    shipped = shipped_machines(agent)
    coupling = load_coupling("host").assemble({m.name: m for m, _who in shipped})
    names = coupling.machines_for({p["kind"] for p in agent["plugins"]})
    own = {m.name for m, _who in shipped}
    parts = [
        check_plugin({"slot": "machine", "kind": "machine_conformance", "name": n, "params": {}, "ref": None}, run=run)
        for n in names
        if n not in own
    ]
    present = {n: t for n, t in coupling.tables().items() if n in {*names, *own}}
    bad = [*coupling.problems(present), *coupling.api_problems(present)] if present else []
    bad += shipped_machine_problems(agent)
    from mas.testkit.machines.compose import composed

    together = composed(coupling, dict(present), catalog.stop_properties()) if present else []
    return {
        "parts": [
            {
                "name": p["name"],
                "state": p["state"],
                **({"why": p["why"]} if "why" in p else {}),
                **({"verdicts": p["verdicts"], "outside": p["outside"]} if "verdicts" in p else {}),
            }
            for p in parts
        ],
        "links": coupling.links_among([*names, *own]),
        "problems": bad,
        "composed": together,
        "core_missing": {n: why for n, why in catalog.core_machines().items() if n not in {*names, *own}},
        "proofs": proofs_of(present, keys=keys),
    }


def proofs_of(tables: dict[str, Any], *, keys: Any = None) -> dict[str, dict]:
    """The state of each built-in table's proof file (``<machine>.proof.json`` beside it): ``proven``, ``bounded``,
    ``unproven`` (no file: the default, nothing is asked), ``changed`` (the table was edited after it was checked) or
    ``invalid``. A table a plugin ships has no directory here, so it reads ``unproven``. ``keys`` is
    ``key_id -> public key`` (default: ``trusted-keys.yaml`` of the config directory)."""
    from mas.runtime.machines import proof, spec
    from mas.runtime.xdg import mas_config_dir

    if keys is None:
        keys = proof.trusted_keys(mas_config_dir() / "trusted-keys.yaml")
    builtin = {p.name.removesuffix(".yaml") for p in spec.SPECS.glob("*.yaml")}
    return {
        name: {"state": got.state, "detail": got.detail, "bounds": dict(got.bounds)}
        for name, table in sorted(tables.items())
        for got in [proof.check(table, proof.certificate_path(table, spec.SPECS) if name in builtin else None, keys)]
    }


def proof_failures(proofs: dict[str, dict], require: str = "off") -> list[str]:
    """The tables whose proof state fails the run: a ``changed`` or ``invalid`` file always, a table with no file
    (``unproven``) only when ``require`` is ``refuse``."""
    fails = {"changed", "invalid"} | ({"unproven"} if require == "refuse" else set())
    return [f"{n}: {p['state']}" for n, p in proofs.items() if p["state"] in fails]


def _shipped_files(agent: dict) -> list[tuple[dict, Path]]:
    """The machine files the plugins of this agent ship, with the plugin that ships each (a ``module.machine.yaml`` next
    to the module; in the folder of a package its ``machine.yaml`` and every ``*.machine.yaml``)."""
    import importlib.util

    from mas.runtime.machines.coupling import plugin_machine_files

    out: list[tuple[dict, Path]] = []
    for plugin in agent["plugins"]:
        ref = plugin.get("ref") or ""
        module = str(ref).split(":", 1)[0]
        try:
            found = importlib.util.find_spec(module) if module else None
        except (ImportError, ValueError):
            found = None
        if found and found.origin:
            out += [(plugin, path) for path in plugin_machine_files(found.origin)]
    return out


def _serve_shipped(plugin: dict) -> None:
    """Import the ``machines`` module of the package of a plugin, which serves the groups of the commands its machine
    files ask for (a package without one ships no commands)."""
    import importlib.util

    module = str(plugin.get("ref") or "").split(":", 1)[0]
    found = importlib.util.find_spec(module) if module else None
    if found is None:
        return
    package = module if found.submodule_search_locations is not None else module.rpartition(".")[0]
    if package and importlib.util.find_spec(f"{package}.machines") is not None:
        importlib.import_module(f"{package}.machines")


def shipped_machines(agent: dict) -> list[tuple[Any, str]]:
    """The machines the plugins of this agent ship that read and pass the rules of a spec, with the plugin that ships
    each. One that does not is reported by :func:`shipped_machine_problems`."""
    from mas.runtime.machines.spec import load_file

    out: list[tuple[Any, str]] = []
    for plugin, path in _shipped_files(agent):
        try:
            _serve_shipped(plugin)
            out.append((load_file(path), f"{plugin['kind']} {plugin['name'] or plugin.get('ref')}"))
        except ValueError:
            continue
    return out


def shipped_machine_problems(agent: dict) -> list[str]:
    """What a plugin's own machine files get wrong: a machine that breaks a rule of the spec fails the plugin.

    A plugin ``module.py`` ships ``module.machine.yaml`` next to it (a package: ``machine.yaml`` and every
    ``*.machine.yaml`` of its folder)."""
    from mas.runtime.machines.effects import problems as effect_problems
    from mas.runtime.machines.spec import check_properties, load_file

    out: list[str] = []
    for plugin, path in _shipped_files(agent):
        who = f"{plugin['kind']} {plugin['name'] or plugin.get('ref')}"
        try:
            _serve_shipped(plugin)
            machine = load_file(path)
            out += [f"{who}: {p}" for p in (*check_properties(machine), *effect_problems(machine))]
        except ValueError as exc:
            out.append(f"{who}: {exc}")
    return out


def carried_problems(agents: dict[str, dict], specs: dict[str, dict], links: dict[str, Any]) -> list[str]:
    """What is wrong with the state that travels between the agents of a team (the verify-time refusal): one line per
    failed property of an edge (see :mod:`mas.testkit.transport`). A peer whose agent was not given cannot be checked:
    that is a problem too, not a skip."""
    return transport.problems_of(carried_report(agents, specs, links))


def carried_report(
    agents: dict[str, dict], specs: dict[str, dict], links: dict[str, Any], *, run: bool = False, keys: Any = None
) -> dict[str, Any]:
    """The verdict of every edge that carries state, per property, with the contract's own verdicts and the limits.
    With ``keys`` (a key store) the key an edge names must also resolve in it."""
    shipped = {a: [m for m, _who in shipped_machines(item)] for a, item in agents.items()}
    return transport.transport_report(agents, specs, links, shipped, run=run, keys=keys)


def whole_report(agents: dict[str, dict], specs: dict[str, dict], links: dict[str, Any], *, run: bool = False) -> dict:
    """The whole-MAS checks (:mod:`mas.testkit.whole_mas`) on the team: the tables each agent's plugins ship, the
    delegation edges, the links and who waits for whom. With ``run`` the kit that checks the checks runs too."""
    tables = {a: [m for m, _who in shipped_machines(item)] for a, item in agents.items()}
    waits = {a: waits_on(spec) for a, spec in specs.items()}
    out = whole_mas.report(whole_mas.team_of(tables, specs, links, waits))
    out["kit"] = whole_mas.kit_rows(run=run)
    out["ok"] = out["ok"] and all(r["state"] != "fail" for r in out["kit"])
    return out


def required(agent: dict, wanted: list[str]) -> list[dict]:
    """Each wanted guarantee (a property id, ``kind.id`` or a class) against this agent: what carries it and whether
    every carrier is guaranteed. Nothing carrying it is a failure too: a guarantee asked for and not given."""
    rows = []
    for want in wanted:
        carriers = []
        for plugin in agent["plugins"]:
            for prop in plugin.get("properties", []):
                if want in (prop["id"], f"{plugin['kind']}.{prop['id']}", prop["class"]):
                    carriers.append((f"{plugin['kind']} {plugin['name'] or plugin['ref']}", prop))
        for prop in agent["spec_properties"]:
            if want in (prop["id"], prop["class"]):
                carriers.append(("the spec", prop))
        carriers += [("the MAS", p) for p in agent.get("mas_properties", []) if want == f"mas.{p['id']}"]
        bad = [
            f"{who}: {p['id']} {p['state'].replace('_', ' ')}"
            for who, p in carriers
            if p["state"] not in ("guaranteed", "bounded")
        ]
        if not carriers:
            rows.append({"wanted": want, "state": "absent", "why": "nothing in this spec carries it"})
        elif bad:
            rows.append({"wanted": want, "state": "not_guaranteed", "why": "; ".join(bad)})
        else:
            rows.append({"wanted": want, "state": "guaranteed", "why": f"{len(carriers)} place(s)"})
    return rows


def verify(
    agents: dict[str, dict],
    *,
    run: bool = False,
    strict: bool = False,
    complete: bool = False,
    require: list[str] | None = None,
    infra: Any = None,
    links: dict[str, Any] | None = None,
    keys: Any = None,
    core_machines: bool = False,
    require_proofs: str = "off",
    proof_keys: Any = None,
    mas: bool = False,
) -> dict:
    """``agents`` maps an agent id to ``{"spec": {...}, "findings": [str]}`` (findings the caller already made on
    the spec, such as a need a design pattern's card states and the agent does not meet).

    ``ok`` is false when a plugin or the spec violates a property; ``strict`` also when a plugin is not known to hold;
    ``complete`` also when a property of a plugin or of the spec is not guaranteed; ``require`` (property ids,
    ``kind.id`` or classes) also when one of them is not guaranteed everywhere it applies, or applies nowhere. ``keys``
    (optional, off by default) is the key store that must hold the signing key of each edge that requires one.
    ``core_machines`` (off by default; ``engine.require_core_machines`` of the RuntimeEngine spec) also fails an agent
    that does not bring a core machine of the runtime (``core: true`` in the catalogue).
    ``require_proofs`` (``off``, ``warn``, ``refuse``; ``engine.require_proofs``) is what a table with no proof file
    means: nothing (``off``, the default), a line (``warn``) or a failure (``refuse``); a proof file that is ``changed``
    or ``invalid`` always fails. ``proof_keys`` is the trusted keys (default: the config directory's). ``mas`` (off by
    default) also runs the whole-MAS checks over every agent and edge: each is ``proven``, ``bounded``, ``unproven`` or
    ``violated``, and the last two fail the run."""
    if require_proofs not in ("off", "warn", "refuse"):
        raise ValueError(f"require_proofs is one of off, warn, refuse, not {require_proofs!r}")
    report: dict[str, Any] = {"agents": {}, "ok": True, "catalog": catalog.digest(), "require_proofs": require_proofs}
    if core_machines:
        report["core_machines"] = True
    specs = {agent_id: _agent_spec(item) for agent_id, item in agents.items()}
    whole = None
    if mas:
        entries = {a: {"plugins": plugins_of(spec)} for a, spec in specs.items()}
        whole = report["whole_mas"] = whole_report(entries, specs, links or {}, run=run)
        report["ok"] = whole["ok"]
    for agent_id, item in agents.items():
        plugins = [check_plugin(e, run=run) for e in plugins_of(item.get("spec") or {})]
        agent = {"plugins": plugins, "findings": list(item.get("findings") or [])}
        agent["spec_properties"] = spec_properties(agent, agent_id=agent_id, specs=specs, infra=infra, run=run)
        agent["composition"] = composition(agent)
        agent["machines"] = machines(agent, run=run, keys=proof_keys)
        agent["mas_properties"] = mas_properties(agent, whole)
        agent["rating"] = rating.rate_spec(plugins)
        report["agents"][agent_id] = agent
        if require:
            agent["required"] = required(agent, list(require))
            if any(r["state"] != "guaranteed" for r in agent["required"]):
                report["ok"] = False
        unknown = {"stale", "invalid", "missing", "unloadable", "no_contract"}
        props = [p for pl in plugins for p in pl.get("properties", [])] + agent["spec_properties"]
        if any(p["state"] == "violated" for p in props) or any(
            pl["state"] in ("violated", "unloadable") for pl in plugins
        ):
            report["ok"] = False
        if any(p["state"] == "violated" for p in agent["mas_properties"]):
            report["ok"] = False
        if agent["machines"]["problems"] or any(m["state"] == "violated" for m in agent["machines"]["parts"]):
            report["ok"] = False
        if core_machines and agent["machines"]["core_missing"]:
            report["ok"] = False
        if proof_failures(agent["machines"]["proofs"], require_proofs):
            report["ok"] = False
        if strict and any(m["state"] in unknown for m in agent["machines"]["parts"]):
            report["ok"] = False
        if strict and any(pl["state"] in unknown for pl in plugins):
            report["ok"] = False
        if complete and any(p["state"] != "guaranteed" for p in props):
            report["ok"] = False
        if complete and any(p["state"] not in ("guaranteed", "bounded", "off_path") for p in agent["mas_properties"]):
            report["ok"] = False
    report["transport"] = carried_report(report["agents"], specs, links or {}, run=run, keys=keys)
    report["carried"] = transport.problems_of(report["transport"])
    if report["carried"]:
        report["ok"] = False
    return report


def _count(props: list[dict]) -> str:
    n = {s: sum(p["state"] == s for p in props) for s in ("guaranteed", "violated", "not_checked", "gap")}
    return f"{n['guaranteed']} of {len(props)} properties guaranteed" + "".join(
        f", {n[s]} {s.replace('_', ' ')}" for s in ("violated", "not_checked", "gap") if n[s]
    )


def _totals(agent: dict) -> dict[str, int]:
    props = [p for pl in agent["plugins"] for p in pl.get("properties", [])] + agent["spec_properties"]
    return {k: sum(p["state"] == k for p in props) for k in ("guaranteed", "violated", "not_checked", "gap")}


_SEVERITY = ("high", "medium", "low")


def _label(prop: dict) -> str:
    kind = prop.get("gap_kind")
    return f"gap/{kind}" if kind else prop["state"].replace("_", " ")


def _mas_line(prop: dict, verbose: bool) -> list[str]:
    """The lines of a property of the whole machine or MAS: a gap is always named, with its reason; a guarantee in
    words, and the kernel assumptions it rests on, when ``verbose``."""
    label = _label(prop)
    head = f"  mas {label:12} {prop['id']}: {prop['why'] if prop['state'] != 'guaranteed' else prop['statement']}"
    if prop["state"] != "guaranteed" and not verbose or not prop.get("assumes"):
        return [head]
    rests = ", ".join(f"{a['id']} ({a['level']})" for a in prop["assumes"])
    return [head, f"      rests on: {rests}"]


def render(
    report: dict, *, verbose: bool = False, gaps: bool = False, details: bool = False, trace: bool = False
) -> str:
    """By default only what is wrong: violated properties, plugins not known to hold, guarantees asked for and not
    given, and one line of totals. ``gaps`` also lists what is not checked; ``verbose`` lists everything, with each
    guarantee in words. A violated property shows its severity, class, tier, invariant ids and statement, most severe
    first; ``details`` adds the message of each failed invariant and ``trace`` names the command that prints its failing
    trace (the certificate keeps verdicts, not traces)."""
    lines = []
    violated_rows: list[tuple[str, dict]] = []
    for agent_id, agent in report["agents"].items():
        lines.append(f"agent {agent_id}")
        for p in agent["plugins"]:
            who = f"{p['kind']} {p['name'] or p['ref']}" + (" (custom)" if p["custom"] else "")
            if "properties" not in p:
                lines.append(f"  UNKNOWN     {who}: {p['why']}")
                continue
            bad = p["state"] == "violated"
            if bad or verbose:
                label = "VIOLATED   " if bad else "CERTIFIED  "
                lines.append(f"  {label} {who}: {_count(p['properties'])}  [{p['certificate'][:19]}]")
            r = p.get("rating") or rating.rate(p["properties"])
            if verbose or (r["grade"] and r["grade"] not in "AB"):
                lines.append(f"      rating {rating.line(r)}")
            if verbose:
                lines += [
                    f"        {cls}: {row['score']}% of {row['properties']} (coverage {row['coverage']}%)"
                    for cls, row in r["by_class"].items()
                    if row["score"] is not None
                ]
            for prop in sorted(p["properties"], key=lambda q: _SEVERITY.index(q.get("severity", "medium"))):
                if prop["state"] == "violated":
                    violated_rows.append((f"{p['kind']} {p['name'] or p['ref']}", prop))
                    ids = ", ".join(prop.get("invariants") or [])
                    lines.append(
                        f"      VIOLATED [{prop['severity']}] {prop['class']}/{prop['tier']}  {prop['id']} ({ids})"
                    )
                    lines.append(f"          {prop.get('statement', '')}")
                    if details or verbose:
                        lines.append(f"          {prop['why']}")
                    if trace:
                        lines.append(
                            f"          trace: mas-ctl verify --plugin {p['kind']} {p['name'] or p['ref']} --trace"
                        )
                elif prop["state"] != "guaranteed" and (gaps or verbose):
                    lines.append(f"      {_label(prop):12} {prop['id']}: {prop['why']}")
                elif verbose:
                    lines.append(f"      guaranteed   {prop['id']}: {prop.get('statement', '')}")
        for prop in agent["spec_properties"]:
            if prop["state"] == "violated" or (prop["state"] != "guaranteed" and (gaps or verbose)):
                lines.append(f"  spec {_label(prop):12} {prop['id']}: {prop['why']}")
            elif verbose:
                lines.append(f"  spec guaranteed   {prop['id']}: {prop.get('statement', '')}")
        for r in agent.get("required", []):
            mark = "ok" if r["state"] == "guaranteed" else "FAILED"
            lines.append(f"  required {r['wanted']}: {mark} ({r['why']})")
        sr = agent.get("rating") or rating.rate_spec(agent["plugins"])
        if verbose and sr["grade"]:
            lines.append(f"  spec rating (weakest link): grade {sr['grade']}, weakest {sr['weakest']}")
            for cls, row in sr["by_class"].items():
                drag = f"; drag: {', '.join(row['drag'])}" if row["drag"] else ""
                lines.append(f"      {cls}: {row['score']}% ({row['weakest']}){drag}")
        if verbose:
            comp = agent["composition"]
            for cls, row in sorted(comp["classes"].items()):
                lines.append(f"  composed {cls}: {row['state']} ({row['guaranteed']}/{row['total']})")
                lines += [f"      open: {o}" for o in row["open"]]
            if comp["not_composing"]:
                lines.append(f"  not composed (need a check of the whole): {', '.join(comp['not_composing'])}")
        for prop in agent.get("mas_properties", []):
            if prop.get("whole_mas") and "whole_mas" in report:
                continue  # a property of the team is said once, in the whole-MAS section
            line = _mas_line(prop, verbose)
            if line and (prop["state"] in ("violated", "gap") or gaps or verbose):
                lines += line
        mach = agent.get("machines") or {"parts": [], "links": [], "problems": []}
        lines += [f"  machine port problem: {b}" for b in mach["problems"]]
        lines += [f"  machine {m['name']} violated" for m in mach["parts"] if m["state"] == "violated"]
        if report.get("core_machines"):
            lines += [f"  core machine missing: {n}: {why}" for n, why in (mach.get("core_missing") or {}).items()]
        for name, got in (mach.get("proofs") or {}).items():
            if got["state"] in ("proven", "bounded") and verbose:
                within = f" within {got['bounds']}" if got["state"] == "bounded" and got["bounds"] else ""
                lines.append(f"  proof {name}: {got['state']}{within}")
            elif got["state"] == "unproven" and (verbose or report.get("require_proofs") != "off"):
                lines.append(f"  proof {name}: unproven (no proof file)")
            elif got["state"] in ("changed", "invalid"):
                lines.append(f"  proof {name}: {got['state']} PROBLEM: {got['detail']}")
        if verbose and mach["parts"]:
            lines.append("  machines: " + ", ".join(f"{m['name']} ({m['state']})" for m in mach["parts"]))
            lines += [f"      {k['from']} -> {k['to']}" for k in mach["links"]]
        t = _totals(agent)
        left = t["not_checked"] + t["gap"]
        more = "" if gaps or verbose or not left else f"; {left} not checked (--gaps lists them)"
        lines.append(f"  {t['guaranteed']} guaranteed, {t['violated']} violated{more}")
        if t["violated"]:
            sev = {s_: sum(q["severity"] == s_ for _, q in violated_rows) for s_ in _SEVERITY}
            cls = sorted({q["class"] for _, q in violated_rows})
            lines.append(
                "  violated by severity: "
                + ", ".join(f"{n} {s_}" for s_, n in sev.items())
                + f"; by class: {', '.join(cls)}"
            )
            if not (trace and details):
                flags = [
                    f
                    for f, on in (
                        ("--trace for the failing trace", trace),
                        ("--details for the messages", details or verbose),
                    )
                    if not on
                ]
                lines.append(f"  re-run with {' and '.join(flags)}")
        violated_rows = []
    lines += transport.render_lines(report["transport"], verbose=verbose) if "transport" in report else []
    lines += [f"carried state problem: {b}" for b in report.get("carried", [])]
    lines += whole_mas.render_lines(report["whole_mas"], verbose=verbose) if "whole_mas" in report else []
    problem = any(p["state"] == "violated" for a in report["agents"].values() for p in a["plugins"])
    unknown = sum("properties" not in p for a in report["agents"].values() for p in a["plugins"])
    if not report["ok"]:
        lines.append("not verified")
    elif unknown:
        lines.append(f"no violation found; {unknown} plugin(s) not known to hold (--strict fails on them)")
    else:
        lines.append("no violation found" if not problem else "not verified")
    return "\n".join(lines)
