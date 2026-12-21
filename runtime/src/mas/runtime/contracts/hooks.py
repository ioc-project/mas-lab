#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The hook names each plugin contract declares.

A plugin implements the hooks it wants and may leave out the optional ones. The runtime finds an
optional hook by name, and only through :func:`hook`, which refuses a name the contract does not
declare. A hook the runtime dispatches but no contract declares is therefore an error at once, and
``runtime/tests/test_contract_hooks.py`` finds it without running anything.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

HOOKS: dict[str, frozenset[str]] = {
    # GovernancePlugin, AdmissionPolicy and HitlResolveVerifier (contracts/governance.py), plus the
    # transition feed and its filters.
    "governance": frozenset(
        {
            "evaluate_egress",
            "admission_refusal",
            "evaluate_hitl_resolve",
            "on_transition",
            "transition_filters",
        }
    ),
    # IngressGovernancePlugin (contracts/governance.py)
    "ingress_governance": frozenset({"evaluate_ingress"}),
    # the error recovery plugins of library-standard (lib/governance/error_recovery.py)
    "error_recovery": frozenset({"decide"}),
    # Observability plugins are told each transition
    "observability": frozenset({"on_transition"}),
    # JournalStore (machines/journal.py)
    "journal": frozenset({"append"}),
}


def hook(plugin: object, contract: str, name: str) -> Callable[..., Any] | None:
    """``plugin``'s hook ``name`` of ``contract``, or ``None`` when it does not implement it."""
    if name not in HOOKS[contract]:
        raise KeyError(f"{name!r} is not a hook of the {contract} contract")
    found = getattr(plugin, name, None)
    return found if callable(found) else None
