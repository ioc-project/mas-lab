#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The verdicts of the default governance policy, over a grid of specs and calls.

Written against the interface that did not move (a spec in, a verdict out), so the same code ran on the runtime that
decided the profiles itself and runs on the ``policy`` plugin: ``data/policy_parity.json`` is what the first one
answered. ``python policy_parity.py <out.json>`` writes it (run it on the tree to be compared).
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import sys
from typing import Any

from mas.runtime.contracts.governance import EgressIntentView, IngressIntentView
from mas.runtime.edge.gov_chain import evaluate_egress_at_chokepoint, evaluate_ingress_chain
from mas.runtime.spec.gov import build_kernel_config, parse_gov_spec

PROFILES = (
    "PERMISSIVE",
    "BLOCK_DESTRUCTIVE",
    "HITL_DESTRUCTIVE",
    "LOG_ALL",
    "MODIFY_DESTRUCTIVE",
    "TERMINATE_DESTRUCTIVE",
    "SKIP_DESTRUCTIVE",
    "BLACKLIST_DESTRUCTIVE",
    "RETRY_DESTRUCTIVE",
)
INGRESS_PROFILES = ("PERMISSIVE", "RETRY_ON_ERROR", "BLOCK_ON_ERROR", "SKIP_ON_ERROR")
POLICIES: dict[str, list[dict[str, Any]]] = {
    "none": [],
    "match": [
        {
            "name": "no-shadow",
            "trigger": {
                "on": "tool_input",
                "tool": "*",
                "condition": 'arguments.destination == "Shadowmere"',
                "evaluation": "deterministic",
            },
            "action": "block",
            "params": {"message": "Restricted destination: Shadowmere"},
        }
    ],
    "other": [
        {
            "name": "ask-big",
            "trigger": {"on": "tool_input", "tool": "lookup", "condition": "arguments.n > 3"},
            "action": "hitl",
        },
        {"name": "off", "enabled": False, "trigger": {"on": "tool_input"}, "action": "terminate"},
    ],
}
# who carries the keys: nobody (the spec lists no plugin), the reference plugin, or a plugin that does not read them
CARRIERS = ("none", "sample_governance", "budget")


def specs() -> dict[str, Any]:
    """Every binding of the grid, by a key that says what it holds."""
    out = {}
    for carrier, profile, block, hitl, ingress, policies in itertools.product(
        CARRIERS, PROFILES, (False, True), (False, True), INGRESS_PROFILES, POLICIES
    ):
        if ingress != "PERMISSIVE" and (profile, block, hitl, policies) != ("BLOCK_DESTRUCTIVE", False, False, "none"):
            continue  # the ingress profile does not meet the egress ones: cross it with the default egress only
        keys = {
            "gov_policy_profile": profile,
            "gov_block_destructive": block,
            "hitl_on_tool": hitl,
            "gov_ingress_profile": ingress,
        }
        if POLICIES[policies]:
            keys["policies"] = POLICIES[policies]
        if carrier == "none":
            binding = dataclasses.replace(
                parse_gov_spec([]), **{k: v for k, v in keys.items() if k != "policies"}, policies=POLICIES[policies]
            )
        else:
            binding = parse_gov_spec([{carrier: keys}])
        out[f"{carrier}|{profile}|{int(block)}|{int(hitl)}|{ingress}|{policies}"] = binding
    out["none|defaults"] = parse_gov_spec([])
    out["sample_governance|defaults"] = parse_gov_spec(["sample_governance"])
    out["budget|defaults"] = parse_gov_spec(["budget"])
    return out


def intents() -> list[EgressIntentView]:
    grid = [
        ("TOOL_CALL", d, t, a)
        for d, t, a in itertools.product(
            (False, True), ("lookup", ""), ({"destination": "Shadowmere"}, {"destination": "Elsewhere", "n": 9}, None)
        )
    ]
    grid += [("LLM_CALL", False, "", None), ("LLM_CALL", True, "", None), ("CLIENT_RESPONSE", False, "", None)]
    return [
        EgressIntentView(op=op, destructive=d, correlation_id=n, tool_name=t, tool_arguments=a)
        for n, (op, d, t, a) in enumerate(grid, start=1)
    ]


def returns() -> list[tuple[IngressIntentView, bool]]:
    return [
        (IngressIntentView(response_kind=kind, error_text="boom" if kind == "ERROR" else "", max_retries=2), skip)
        for kind, skip in itertools.product(("ERROR", "TOOL_RESULT", "MODEL_TEXT"), (False, True))
    ]


def _egress(config: Any, intent: EgressIntentView, approved: bool) -> list[str]:
    try:
        verdict = evaluate_egress_at_chokepoint(intent, config=config, hitl_gov_override=approved)
    except Exception as exc:  # noqa: BLE001 (a policy that raises is an answer too: the kernel fails closed on it)
        return ["raised", type(exc).__name__]
    return [verdict[0].value, verdict[1], verdict[2]]


def _ingress(config: Any, view: IngressIntentView, skip: bool) -> list[str]:
    if hasattr(config, "gov_ingress_profile"):  # the runtime that decided it: the kernel put the profile in the view
        view = dataclasses.replace(view, profile=config.gov_ingress_profile)
    try:
        decision = evaluate_ingress_chain(view, config=config, skip_hitl=skip)
    except Exception as exc:  # noqa: BLE001
        return ["raised", type(exc).__name__]
    return [decision.action.value, decision.message]


def verdicts() -> dict[str, dict[str, list[list[str]]]]:
    """``{spec: {"egress": [[decision, policy, reason] per call, without then with an approval], "ingress": [...]}}``"""
    out: dict[str, dict[str, list[list[str]]]] = {}
    for key, binding in specs().items():
        config = build_kernel_config(binding)
        out[key] = {
            "egress": [_egress(config, intent, approved) for approved in (False, True) for intent in intents()],
            "ingress": [_ingress(config, view, skip) for view, skip in returns()],
        }
    return out


def tabulate(table: dict[str, dict[str, list[list[str]]]]) -> dict[str, Any]:
    """The same table with each distinct answer written once (the table is large, the answers are few)."""
    answers: list[list[str]] = []
    index: dict[str, int] = {}

    def of(row: list[str]) -> int:
        key = json.dumps(row)
        if key not in index:
            index[key] = len(answers)
            answers.append(row)
        return index[key]

    return {
        "answers": answers,
        "specs": {
            key: {side: [of(row) for row in rows] for side, rows in sides.items()} for key, sides in table.items()
        },
    }


if __name__ == "__main__":
    with open(sys.argv[1], "w", encoding="utf-8") as handle:
        json.dump(tabulate(verdicts()), handle, sort_keys=True, separators=(",", ":"))
