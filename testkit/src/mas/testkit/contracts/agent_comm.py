#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared checks for an agent_comm link. Pass real endpoints; do not hardcode a plugin."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from mas.library.standard.lib.comm.capabilities import CAPABILITY_FLAGS
from mas.library.standard.lib.comm.headers import bound_headers, get_headers
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

OnRequestSetter = Callable[[int, Callable[..., str]], None]


async def check_agent_comm(
    endpoints: Sequence[Any],
    *,
    on_request: OnRequestSetter | None = None,
    ping: str = "ping",
    ack_prefix: str = "ack:",
) -> None:
    """Run send, header, and capability checks. Reply is ``ack_prefix + ping``."""
    if len(endpoints) < 3:
        raise ValueError("check_agent_comm needs at least three endpoints")
    a, b, c = endpoints[0], endpoints[1], endpoints[2]
    if a is b or b is c or a is c:
        raise AssertionError("check_agent_comm needs three distinct endpoints")
    await _assert_unicast(a, b, ping=ping, expected=f"{ack_prefix}{ping}")
    if on_request is not None:
        await _assert_unicast_headers(a, b, on_request, ack_prefix=ack_prefix)
    caps = a.capabilities()
    missing = [flag for flag in CAPABILITY_FLAGS if flag not in caps]
    if missing:
        raise AssertionError(f"capabilities() omitted {missing}")
    for flag, value in caps.items():
        if flag in CAPABILITY_FLAGS and type(value) is not bool:
            raise AssertionError(f"capability {flag!r} is not a bool")


async def _assert_unicast(a: Any, b: Any, *, ping: str, expected: str) -> None:
    reply = await a.asend(str(b.agent_id), ping)
    if reply != expected:
        raise AssertionError(f"unicast reply {reply!r}")
    try:
        await a.asend("missing-peer", "x")
    except AgentCommError:
        return
    raise AssertionError("unicast to a missing peer must raise AgentCommError")


def _assert_subset(expected: dict[str, str], seen: dict[str, str], where: str) -> None:
    missing = {k: v for k, v in expected.items() if seen.get(k) != v}
    if missing:
        raise AssertionError(f"{where}: headers {missing!r} did not arrive (saw {seen!r})")


async def _assert_unicast_headers(
    a: Any,
    b: Any,
    on_request: OnRequestSetter,
    *,
    ack_prefix: str,
) -> None:
    seen: list[dict[str, str]] = []

    def _handler(task: str, **_kw: Any) -> str:
        seen.append(get_headers())
        return f"{ack_prefix}{task}"

    on_request(1, _handler)
    explicit = {"x-check": "explicit"}
    if await a.asend(str(b.agent_id), "h1", headers=explicit) != f"{ack_prefix}h1":
        raise AssertionError("unicast with headers changed the reply")
    _assert_subset(explicit, seen[-1], "unicast explicit")
    hop = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    with bound_headers({"x-ambient": "ambient", "x-check": "ambient", "traceparent": hop}):
        await a.asend(str(b.agent_id), "h2", headers=explicit)
        arrived = seen[-1]
        _assert_subset({"x-check": "explicit"}, arrived, "unicast merge explicit wins")
        if arrived.get("x-ambient") == "ambient":
            raise AssertionError("a non-hop ambient header rode the send")
        if "traceparent" not in arrived:
            raise AssertionError("hop-safe ambient traceparent did not ride the send")
        if get_headers().get("x-check") != "ambient":
            raise AssertionError("receiver headers leaked into the sender context")
    if "x-ambient" in get_headers():
        raise AssertionError("ambient headers leaked out of their block")
