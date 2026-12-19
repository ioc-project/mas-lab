#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``remote-hook``: a ``lifecycle_hook`` that runs on another process or host, over a remote call stack.

The contract name is ``lifecycle_hook``. A non-blocking row, and every closing or failure event, is told with
``notify``: the request is sent and the answer is not read. A blocking row hears an opening event (``agent.opened``,
``run.started``) in three steps: ``prepare`` (the remote answers ok or refuses), then, once the agent or run is
really open, ``commit``; or ``abort`` when it did not open. Every request carries a deadline, so the remote end can
drop what it holds for a ``prepare`` whose ``commit`` or ``abort`` never comes. A call with no answer by ``timeout``
fails like any hook.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from collections.abc import Mapping
from typing import Any, ClassVar
from urllib.parse import urlsplit

from mas.runtime.secrets.errors import SecretRefError
from mas.runtime.secrets.ref import check_http_header_secrets

from library_ioa.plugins.remote_call.layer import RemoteCallLayer
from library_ioa.plugins.remote_call.transports import FORMS, transport_for

CONTRACT = "lifecycle_hook"
OPENINGS = frozenset({"agent.opened", "run.started"})
DEFAULT_TIMEOUT_S = 30.0


class RemoteHook:
    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = True  # a refusal at prepare can stop a start; a row may say `blocking: false`
    events: ClassVar[frozenset[str]] = frozenset(
        {"agent.opened", "agent.closed", "agent.failed", "run.started", "run.ended", "run.failed"}
    )
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "minLength": 1, "description": f"Where the hook runs: {FORMS}."},
            "headers": {
                "type": "object",
                "description": "Request headers. A header that carries a credential (Authorization, ...) is a "
                "{secret: NAME} reference, sent only to the origin of url.",
            },
            "timeout": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
        },
        "examples": [{"url": "local://echo"}],
    }

    def __init__(self) -> None:
        self._txn: dict[tuple[str, str], str] = {}

    def check(self, run: Any, params: Mapping[str, Any]) -> list[str]:
        url = str(params.get("url") or "")
        problems = []
        if urlsplit(url).scheme.lower() not in {"http", "https", "local"}:
            problems.append(f"params.url {url.split('?')[0][:80]!r} is not {FORMS}")
        try:
            check_http_header_secrets(params.get("headers"), path="params.headers")
        except SecretRefError as exc:
            problems.append(str(exc))
        return problems

    def on(self, event: str, ctx: Any) -> None:
        if event in OPENINGS and ctx.blocking:
            self._call(ctx, "prepare", event, wait=True)
        else:
            self._call(ctx, "notify", event, wait=False)

    def commit(self, event: str, ctx: Any) -> None:
        self._call(ctx, "commit", event, wait=True)

    def abort(self, event: str, ctx: Any) -> None:
        self._call(ctx, "abort", event, wait=True)

    def _call(self, ctx: Any, method: str, event: str, *, wait: bool) -> None:
        params = ctx.params
        timeout = float(params.get("timeout") or DEFAULT_TIMEOUT_S)
        body: dict[str, Any] = {
            "event": event,
            "hook": ctx.hook_id,
            "run": {k: getattr(ctx.run, k) for k in ("name", "version", "description", "entry_agent")},
            "agent": dataclasses.asdict(ctx.binding) if ctx.binding is not None else None,
        }
        key = (event, _scope(ctx))
        if method == "prepare":
            body["txn"] = self._txn[key] = uuid.uuid4().hex
        elif method != "notify":
            body["txn"] = self._txn.pop(key, "")
        transport = transport_for(params["url"], headers=params.get("headers"), timeout=timeout)
        layer = RemoteCallLayer.wrap(transport)
        try:
            asyncio.run(layer.acall(CONTRACT, method, body, timeout=timeout, wait=wait))
        finally:
            layer.stop()


def _scope(ctx: Any) -> str:
    return ctx.binding.agent_id if ctx.binding is not None else ""
