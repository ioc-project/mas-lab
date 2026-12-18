#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Ask the identity schemes of the bound agents to ``issue``, so a policy can admit what was issued.

After the identity records are bound, each identity layer step whose scheme declares the ``issue`` capability is built
(its secrets are read through the process resolver, here, in ctl) and asked for the subject it will show. The subjects
of all agents are one shared list, kept on the resolved infra, and the ``Authorization`` rows of a provider that admits
issued subjects get it as their ``subjects`` param. No manifest lists a subject; the work is linear in the agents.
A session that uses no identity never imports the identity library.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Coroutine
from typing import Any

from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.identity import iter_uses


class IssueError(ValueError):
    """A scheme that could not issue. Names the agent and the record, never a value."""


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:  # a host already inside a loop
        return pool.submit(asyncio.run, coro).result()


def issue_subjects(resolved: ResolvedInfra, record: str | None = None) -> dict[str, dict[str, str]]:
    """``{agent: {identity id: subject}}`` for every bound identity step whose scheme can issue.

    ``record`` keeps only the steps that use that ``Identity`` record.
    """
    out: dict[str, dict[str, str]] = {}
    uses = [
        use for use in iter_uses(resolved) if use.step.get("params", {}).get("scheme") and record in (None, use.record)
    ]
    if not uses:
        return out
    from mas.library.standard.lib.identity.caller import Caller
    from mas.library.standard.lib.identity.contract import CAP_ISSUE
    from mas.library.standard.lib.identity.registry import lookup_scheme

    for use in uses:
        params = use.step["params"]
        cls = lookup_scheme(str(params["scheme"]))
        if cls is None or CAP_ISSUE not in cls.capabilities:
            continue
        who = f"agent {use.agent!r}, record {use.record!r}"
        try:
            scheme = cls.from_spec(dict(params.get("params") or {}))
            issued = _run(Caller(str(use.record), scheme).issue())
        except Exception as exc:  # a scheme's error is a code and a slug; whatever else may hold a value
            code = str(exc) if exc.__class__.__name__ == "IdentityError" else exc.__class__.__name__
            raise IssueError(f"{who}: the scheme {params['scheme']!r} could not issue ({code})") from None
        out.setdefault(use.agent or "", {}).update(issued)
    return out
