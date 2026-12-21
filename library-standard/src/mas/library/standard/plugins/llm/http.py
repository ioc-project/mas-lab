#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""HTTP client helpers for LLM provider plugins — one POST (TLS is :mod:`mas.library.standard.lib.tls`).

This is engine-execute I/O for ``llm_provider`` plugins. The kernel never
imports this module. Retry is a layer around the provider call.
"""

from __future__ import annotations

import inspect
from typing import Any

from mas.runtime.reliability.classify import is_gateway_refusal, is_retryable_status


def _raise_if_retryable_status(resp: Any) -> Any:
    import httpx

    status = getattr(resp, "status_code", 0)
    if is_retryable_status(status):
        raise httpx.HTTPStatusError(
            f"LLM HTTP {status}",
            request=resp.request,
            response=resp,
        )
    # Also raise for transient gateway/rate-limit 403s (not provider auth 403s).
    if status == 403 and is_gateway_refusal(resp):
        raise httpx.HTTPStatusError(
            f"LLM HTTP {status}",
            request=resp.request,
            response=resp,
        )
    return resp


def _once(client: Any, method: str, url: str, kwargs: dict[str, Any]):
    """The one call, with no I/O in it: it yields what it needs done (``("send", client, method, url, kwargs)``, then
    ``("failed", on_failure, error)`` when the call failed) and takes the outcome back; the sync and async runners
    each apply their own client. 429/5xx raise so a retry layer can re-issue the call."""
    get_client = kwargs.pop("get_client", None)
    on_failure = kwargs.pop("on_failure", None)
    for ignored in ("retry_policy", "circuit_breaker", "retry_target"):
        kwargs.pop(ignored, None)
    c = get_client() if get_client is not None else client
    try:
        return _raise_if_retryable_status((yield "send", c, method, url, kwargs))
    except Exception as exc:
        if on_failure is not None:
            yield "failed", on_failure, exc
        raise


def request_once(client: Any, method: str, url: str, **kwargs: Any) -> Any:
    """One POST/GET. 429/5xx raise so a retry layer can re-issue the call."""
    steps = _once(client, method, url, kwargs)
    try:
        step = next(steps)
        while True:
            try:
                got = step[1].request(*step[2:4], **step[4]) if step[0] == "send" else step[1](step[2])
            except Exception as exc:
                step = steps.throw(exc)
            else:
                step = steps.send(got)
    except StopIteration as stop:
        return stop.value


async def arequest_once(client: Any, method: str, url: str, **kwargs: Any) -> Any:
    """Async twin of :func:`request_once`: the same steps, each awaited."""
    steps = _once(client, method, url, kwargs)
    try:
        step = next(steps)
        while True:
            try:
                if step[0] == "send":
                    got = await step[1].request(*step[2:4], **step[4])
                else:
                    got = step[1](step[2])
                    if inspect.isawaitable(got):
                        got = await got
            except Exception as exc:
                step = steps.throw(exc)
            else:
                step = steps.send(got)
    except StopIteration as stop:
        return stop.value
