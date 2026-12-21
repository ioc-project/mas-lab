#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What `verify` proves about the state that travels between the agents of a team.

The contract (``mas.runtime.boundary.agentcomm.carried``) knows no protocol, and neither does this module: it reads
what each edge ``a -> b`` of the team says about its link and its signing, asks the link plugin what it claims, and
checks the properties that make carried state safe across agents, edge by edge:

* CS-2  the link can negotiate and carry what the tables declare;
* CS-4  an edge that leaves a trusted channel is signed (a key is named), or carries only fields the receiving table
        treats as ``unverified``;
* CS-6  every carried name is owned by a table of the receiver, with a type that holds it;
* CS-7  what a team holds is conserved over the agents and the messages in flight: every table on the edge states a
        conservation property and the kit proves it.

CS-1, CS-3, CS-5 and CS-8 are properties of the halves that implement the contract, not of a team: they are proved by
the kit (``mas.testkit.contracts.carried_state``) on the halves the runtime ships, and reported next to the edges.

An edge is declared where the team already declares it, in ``communication.peers`` of the sending agent::

    communication:
      peers:
        - id: researcher
          link: {type: a2a, params: {carried_state: true}}   # the agent_comm binding of this edge (default: local)
          signing: {required: true, key: planner-signing}    # the key is a reference, never key material

A check that cannot run is a failure, never a skip.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

LIMITS = (
    "the key reference of an edge is checked to be named, not to resolve in a key store: that store is the "
    "deployment's (given a key store, `verify(keys=store)`, it is resolved too, and this limit is not listed)",
    "CS-7 holds when every table on an edge states a conservation property that the kit proves; it does not check "
    "that two tables count in the same unit",
    "CS-1, CS-3, CS-5 and CS-8 are proved on the halves the runtime ships (the contract kit), not on a plugin's own "
    "negotiation or signing code: a plugin that brings its own halves is checked by `mas-testkit validate`",
    "a link is trusted (needs no signature) only when its plugin says it stays in one process",
)

OK, FAIL, NOT_CHECKED = "ok", "fail", "not_checked"


def edges_of(spec: dict) -> dict[str, dict[str, Any]]:
    """``{peer: {enabled, link, signing}}`` of ``spec.communication.peers``; ``link`` and ``signing`` are what the
    edge declares (None when it declares none)."""
    raw = ((spec.get("communication") or {}).get("peers")) if isinstance(spec, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str) and item.strip():
            out[item.strip()] = {"enabled": True, "link": None, "signing": None}
        elif isinstance(item, dict) and str(item.get("id") or "").strip():
            signing = item.get("signing")
            out[str(item["id"]).strip()] = {
                "enabled": item.get("enabled") is not False,
                "link": item.get("link"),
                "signing": signing if isinstance(signing, dict) else None,
            }
    return out


def _row(id_: str, state: str, why: str) -> dict[str, str]:
    return {"id": id_, "state": state, "why": why}


def _conserved(machine: Any) -> tuple[bool, str]:
    """Whether the table states a conservation property and the kit proves every property of it."""
    from mas.runtime.machines.spec import check_properties

    if not any(p.kind == "conservation" for p in machine.properties):
        return False, f"{machine.name} states no conservation property"
    broken = check_properties(machine)
    return (not broken), (broken[0] if broken else f"{machine.name} keeps its conservation property")


def _signing(
    edge: Mapping[str, Any], trusted: bool | None, names: list[str], takes: dict[str, Any], keys: Any = None
) -> dict[str, str]:
    if trusted is None:
        return _row("CS-4", FAIL, "the link plugin is unknown: whether the hop is a trusted channel cannot be told")
    if trusted:
        return _row("CS-4", OK, "the link stays in one process: a trusted channel, no signature needed")
    signing = edge.get("signing") or {}
    if signing.get("required") is True:
        key = str(signing.get("key") or "").strip()
        if key and keys is not None:
            from mas.runtime.boundary.agentcomm.carried import CarriedRefusal, edge_signer

            try:
                edge_signer(keys, signing)
            except CarriedRefusal as refusal:
                return _row("CS-4", FAIL, refusal.why)
            return _row("CS-4", OK, f"signed on a hop that leaves the process, with key `{key}`, held by the key store")
        if key:
            return _row("CS-4", OK, f"signed on a hop that leaves the process, with key `{key}`")
        return _row("CS-4", FAIL, "signing is required on a hop that leaves the process and no key is named")
    loose = sorted(n for n in names if not (takes.get(n) is not None and takes[n].unverified))
    if loose:
        return _row(
            "CS-4", FAIL, f"unsigned hop carries {loose[0]}, which the receiver's table does not treat as unverified"
        )
    return _row("CS-4", OK, "unsigned hop, and every carried name is one the receiver treats as unverified")


def edge_report(
    a: str,
    b: str,
    sender: list[Any],
    receiver: list[Any] | None,
    edge: Mapping[str, Any],
    binding: Any,
    keys: Any = None,
) -> dict[str, Any]:
    """The verdicts of one edge, one row per property."""
    from mas.library.standard.lib.comm.capabilities import binding_type, declared_capabilities, declared_in_process
    from mas.runtime.machines.carry import link_problems, owner_problems, sent_names

    names = sent_names(sender)
    where = f"{a} -> {b}"
    caps = declared_capabilities(binding)
    trusted = declared_in_process(binding)
    rows: list[dict[str, str]] = []
    bad = link_problems(caps, names, where)
    rows.append(_row("CS-2", FAIL if bad else OK, "; ".join(bad) or "the link claims `carries` and `negotiate`"))
    if receiver is None:
        why = f"the agent {b} was not given: what it takes cannot be checked"
        rows += [_row("CS-4", NOT_CHECKED, why), _row("CS-6", FAIL, why), _row("CS-7", FAIL, why)]
    else:
        takes = {f"{m.name}.{c.name}": c for m in receiver for c in m.carries if c.on_receive}
        rows.append(_signing(edge, trusted, names, takes, keys))
        bad = owner_problems(sender, receiver, where)
        rows.append(
            _row(
                "CS-6", FAIL if bad else OK, "; ".join(bad) or "every carried name is owned by a table of the receiver"
            )
        )
        both = [m for m in [*sender, *receiver] if any(c.on_send or c.on_receive for c in m.carries)]
        verdicts = [_conserved(m) for m in both]
        broken = [why for ok, why in verdicts if not ok]
        rows.append(
            _row(
                "CS-7",
                FAIL if broken else OK,
                "; ".join(broken)
                or "every table on the edge conserves what it holds, hands on and receives, so the team's total is "
                "conserved with what is in flight",
            )
        )
    return {
        "edge": where,
        "link": binding_type(binding) or "local",
        "trusted": trusted,
        "names": names,
        "checks": rows,
    }


def contract_rows(*, run: bool) -> list[dict[str, str]]:
    """CS-1 to CS-8 on the halves the runtime ships (``not_checked`` unless ``run``)."""
    from mas.testkit.contracts import carried_state as kit

    if not run:
        return [
            _row(inv_id, NOT_CHECKED, "run with --run to prove it on the halves the runtime ships")
            for inv_id in kit.INVARIANTS
        ]
    return [
        _row(inv_id, OK if verdict == "ok" else FAIL, detail or statement)
        for inv_id, statement, verdict, detail in kit.run_invariants()
    ]


def transport_report(
    agents: dict[str, dict],
    specs: dict[str, dict],
    links: Mapping[str, Any],
    shipped: dict[str, list[Any]],
    *,
    run: bool = False,
    keys: Any = None,
) -> dict[str, Any]:
    """The verdict of every edge that carries state, per property, the contract's own verdicts, and the limits."""
    edges: list[dict[str, Any]] = []
    for a in agents:
        sends = [m for m in shipped[a] if any(c.on_send for c in m.carries)]
        if not sends:
            continue
        for b, edge in edges_of(specs[a]).items():
            if not edge["enabled"]:
                continue
            binding = edge["link"] or links.get(a) or "local"
            edges.append(edge_report(a, b, sends, shipped.get(b) if b in agents else None, edge, binding, keys))
    contract = contract_rows(run=run) if edges else []
    limits = [why for why in LIMITS if keys is None or why is not LIMITS[0]] if edges else []
    return {"edges": edges, "contract": contract, "limits": limits}


def problems_of(report: Mapping[str, Any]) -> list[str]:
    """The failures of a report as lines: one per failed row of an edge or of the contract."""
    out = [
        f"edge {e['edge']}: {r['id']} {r['why']}" for e in report["edges"] for r in e["checks"] if r["state"] == FAIL
    ]
    return out + [f"the contract: {r['id']} {r['why']}" for r in report["contract"] if r["state"] == FAIL]


def render_lines(report: Mapping[str, Any], *, verbose: bool) -> list[str]:
    """One line per edge with its verdict per property (the reason of each when ``verbose``), the contract's verdicts
    in one line, and the limits when ``verbose``. A failure's reason is always in ``problems_of``."""
    lines: list[str] = []
    for e in report["edges"]:
        trust = "trusted channel" if e["trusted"] else "leaves the process" if e["trusted"] is False else "unknown link"
        row = "  ".join(f"{r['id']} {r['state']}" for r in e["checks"])
        lines.append(f"transport {e['edge']} ({e['link']}, {trust}): {', '.join(e['names'])}: {row}")
        if verbose:
            lines += [f"    {r['id']} {r['state']:11} {r['why']}" for r in e["checks"]]
    if report["contract"]:
        lines.append("transport contract: " + "  ".join(f"{r['id']} {r['state']}" for r in report["contract"]))
        if verbose:
            lines += [f"    {r['id']} {r['state']:11} {r['why']}" for r in report["contract"]]
    if verbose and report["edges"]:
        lines.append("transport limits")
        lines += [f"  - {why}" for why in report["limits"]]
    return lines
