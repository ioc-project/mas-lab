#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Bind the ``Authorization`` infra rows to the layers that name a policy.

An ``Authorization`` row holds policies: an id, a provider (an installed ``authorizer`` plugin) and its params. A layer
of a stack or an agent chain (an ``identity`` layer, a link layer) names one with ``authorize: <id>``. When a Flavour
binds the
infra, each such layer gets the policy table with the id it names, and builds the policy itself. Nothing here builds a
policy or imports the authorization library unless a check asks for it.
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.identity import walk_steps


class AuthorizationBindError(ValueError):
    """A layer names a policy no row declares, or names none. Value-free."""


def _named(step: Any) -> Any:
    params = step.get("params") if isinstance(step, dict) else None
    return params.get("authorize") if isinstance(params, dict) else None


def uses_authorization(resolved: ResolvedInfra | None) -> bool:
    """Does any layer of ``resolved`` name a policy still to be bound? Plain dicts only."""
    found: list[bool] = []

    def visit(where: str, agent: str, step: dict[str, Any], chain: bool) -> dict[str, Any]:
        found.append(isinstance(_named(step), str))
        return step

    if resolved is not None:
        walk_steps(resolved, visit, definitions=True)
    return any(found)


def policy_uses(resolved: ResolvedInfra) -> dict[str, list[dict[str, str]]]:
    """Each policy a bound layer names, and where: ``{policy: [{agent, where}]}``."""
    found: dict[str, list[dict[str, str]]] = {}

    def visit(where: str, agent: str, step: dict[str, Any], chain: bool) -> dict[str, Any]:
        named = _named(step)
        if isinstance(named, dict) and named.get("policy"):
            found.setdefault(str(named["policy"]), []).append({"agent": agent or "(every agent)", "where": where})
        return step

    walk_steps(resolved, visit)
    return found


def inline_authorizations(resolved: ResolvedInfra | None) -> ResolvedInfra | None:
    """``resolved`` with each ``authorize: <id>`` replaced by ``{policy: <id>, policies: <the table>}``.

    A layer that already carries the table is left as it is. A layer that names no policy, or one no ``Authorization``
    row declares, raises :class:`AuthorizationBindError`, naming the layer and the known policies.
    """
    if resolved is None or not uses_authorization(resolved):
        return resolved
    table = dict(resolved.authorizations or {})

    def fill(where: str, agent: str, step: dict[str, Any], chain: bool) -> dict[str, Any]:
        named = _named(step)
        if not isinstance(named, str):
            return step
        policy = named.strip()
        if not policy:
            raise AuthorizationBindError(f"{where}: authorize names no policy")
        if policy not in table:
            known = ", ".join(sorted(table)) or "none"
            raise AuthorizationBindError(
                f"{where}: authorize names policy {policy!r}, which no Authorization row declares (known: {known})"
            )
        rows = {pid: {k: v for k, v in row.items() if k != "id"} for pid, row in table.items()}
        return {
            **step,
            "params": {**step["params"], "authorize": {"policy": policy, "policies": copy.deepcopy(rows)}},
        }

    return walk_steps(resolved, fill, definitions=True)


def policy_problems(table: dict[str, dict[str, Any]]) -> list[str]:
    """What is wrong with a table of policies (provider not installed, params, unknown names, loops)."""
    from mas.library.standard.lib.authorize import problems

    return problems({pid: {k: v for k, v in row.items() if k != "id"} for pid, row in table.items()})


def document_problems(data: dict[str, Any]) -> list[tuple[str, str]]:
    """``(path, message)`` for an ``Authorization`` document: the checks above on its ``spec.policies``."""
    rows = [row for row in (data.get("spec") or {}).get("policies") or [] if isinstance(row, dict) and row.get("id")]
    twice = sorted(pid for pid, n in Counter(str(row["id"]) for row in rows).items() if n > 1)
    out = [("spec.policies", f"policy id {pid!r} is declared twice") for pid in twice]
    table = {str(row["id"]): row for row in rows}
    return out + [("spec.policies", message) for message in policy_problems(table)]
