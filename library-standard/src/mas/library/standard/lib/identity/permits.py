#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What lets the wallet's changing tools run: a permit the identity guard leaves for one call it let through.

``identity_delegate`` and ``identity_revoke`` change what an agent can do, so the tool refuses to run unless an
``identity-guard`` of the same agent allowed THIS call (or a human approved the hold on it). With no guard configured
no permit is ever left and the tools stay shut: the protection does not depend on an operator remembering to add the
plugin. A permit belongs to one ``(scope, agent, tool, call)``, where ``call`` is the kernel's correlation id of the
tool call; it is used once and lapses after :data:`TTL_S` seconds, so a permit of one call opens nothing for another.

The rows live in the session ``permits`` map, which belongs to the process: no checkpoint carries it, so a checkpoint
file grants nothing and a backtrack gives no spent permit back. A session map belongs to one run, so its rows carry no
scope; ``scope`` only separates runs in the process fallback used when no session gives a map.
"""

from __future__ import annotations

import threading
import time

from mas.runtime.state.permits import TTL_S, PermitRow, Permits, live_permits

#: The tools that need a permit.
PERMIT_TOOLS = ("identity_delegate", "identity_revoke")

_LOCK = threading.Lock()


def grant(
    scope: str,
    agent: str,
    tool: str,
    call: object,
    *,
    clock=time.time,
    store: Permits | None = None,
) -> None:
    """The guard let call ``call`` of ``tool`` through for ``agent``."""
    now = clock()
    target = store if store is not None else live_permits()
    row_scope = "" if store is not None else str(scope or "")
    with _LOCK:
        target.rows[:] = [row for row in target.rows if 0.0 <= now - row.issued_at < TTL_S]
        target.rows.append(
            PermitRow(scope=row_scope, agent=str(agent or ""), tool=tool, call=str(call or ""), issued_at=now)
        )


def take(
    scope: str,
    agent: str,
    tool: str,
    call: object,
    *,
    clock=time.time,
    store: Permits | None = None,
) -> bool:
    """Use the permit of this call; ``False`` when no guard of this agent left one for it (or it was used)."""
    now = clock()
    row_scope = "" if store is not None else str(scope or "")
    key = (row_scope, str(agent or ""), tool, str(call or ""))
    target = store if store is not None else live_permits()
    with _LOCK:
        for index, row in enumerate(target.rows):
            if (row.scope, row.agent, row.tool, row.call) == key:
                target.rows.pop(index)
                return 0.0 <= now - row.issued_at < TTL_S
    return False


def reset() -> None:
    """Forget every permit (tests)."""
    with _LOCK:
        live_permits().rows.clear()
