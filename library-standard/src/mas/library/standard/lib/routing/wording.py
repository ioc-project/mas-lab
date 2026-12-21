#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The words of a routing error, per kind of name, as the registries that the route table replaces said them.

A message that tests and documents quote is kept: a tool claimed by two providers, a model claimed by two plugins, an
agent with two routes, a tool nobody claims, an agent a ``delegates_to`` names that does not exist."""

from __future__ import annotations

from collections.abc import Sequence

from mas.runtime.contracts.route_table import WILDCARD


def conflict(kind: str, name: str, first: str, second: str, claim: str) -> str:
    if kind == "tool":
        if claim == "explicit":
            return f"tool {name!r} is claimed explicitly by both {first!r} and {second!r}"
        return (
            f"tool {name!r} is advertised by both {first!r} and {second!r} via tools: '*'; "
            "list the name on one provider"
        )
    if kind == "llm":
        if name == WILDCARD:
            return "two llm_provider plugins claimed models: '*'"
        return f"model {name!r} is claimed by two llm_provider plugins ({first} and {second})"
    if kind == "agent":
        return f"agent {name!r} has two routes"
    return f"{kind} {name!r} is claimed by both {first!r} and {second!r} ({claim})"


def unclaimed(kind: str, names: Sequence[str]) -> str:
    if kind == "tool":
        listed = ", ".join(repr(n) for n in names)
        return (
            f"using tools not claimed by any provider: {listed}. "
            "Claim them on a provider plugin, or reintroduce in-process with "
            "a kind: local overlay (tools: '*' or an explicit list)."
        )
    if kind == "agent":
        return "delegates_to references unknown agent(s): " + ", ".join(sorted(names))
    return f"no provider serves {kind} name(s): " + ", ".join(repr(n) for n in names)
