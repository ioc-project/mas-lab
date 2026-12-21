#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Egress host allow-list: BLOCK a tool call whose arguments carry a url to a host that is not listed."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

from mas.runtime.contracts.governance import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision

PLUGIN_ID = "gov_egress_allowlist"
_SCHEMES = {"http", "https", "ws", "wss"}
# A tool call can carry a large argument tree. The walk is bounded so a hostile one cannot stall the gate,
# and a call past a bound is refused, never judged on a part of it.
_MAX_STRINGS = 256
_MAX_DEPTH = 8


class ArgumentsTooLarge(ValueError):
    """The arguments have more strings, or nest deeper, than the gate walks."""


def _strings(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > _MAX_DEPTH:
        raise ArgumentsTooLarge(f"nested deeper than {_MAX_DEPTH}")
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, depth + 1)


def hosts_in(arguments: dict | None) -> list[str]:
    """The lower-case hosts of the http(s)/ws(s) urls (and ``//host`` network-path references) in ``arguments``.

    Raises :class:`ArgumentsTooLarge` past 256 strings or 8 levels: a partial walk would let padding hide a url.
    """
    out: list[str] = []
    for index, text in enumerate(_strings(arguments or {})):
        if index >= _MAX_STRINGS:
            raise ArgumentsTooLarge(f"more than {_MAX_STRINGS} strings")
        text = text.strip()
        try:
            parts = urlsplit(text)
            host = parts.hostname
        except ValueError:
            continue
        if host and (parts.scheme.lower() in _SCHEMES or (not parts.scheme and text.startswith("//"))):
            out.append(host.lower())
    return out


def host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
    """``host`` is listed, or sits under a listed ``*.suffix``. The comparison is on the whole host."""
    return any(
        host == item or (item.startswith("*.") and host.endswith(item[1:]) and host != item[2:]) for item in allowed
    )


def _hosts(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError("allowed_hosts must be a non-empty list; an empty list is refused, not read as open or closed")
    hosts = tuple(str(item).strip().lower() for item in raw)
    if any(not item or item == "*" or "/" in item or ":" in item for item in hosts):
        raise ValueError("allowed_hosts entries are host names or *.suffix, no scheme, port, path or bare *")
    return hosts


class EgressAllowlistPlugin:
    """BLOCK a ``TOOL_CALL`` whose arguments carry an http(s) or ws(s) url to a host not on ``allowed_hosts``,
    or are too large or too deep to judge (more than 256 strings, nested deeper than 8).

    ``allowed_hosts``: host names or ``*.suffix`` (required, non-empty). The comparison is on the whole host.
    """

    plugin_id = "gov_egress_allowlist@v1"

    def __init__(self, allowed_hosts: list[str] | None = None) -> None:
        self.allowed_hosts = _hosts(allowed_hosts)
        if not self.allowed_hosts:
            raise ValueError("allowed_hosts is required: list the hosts a tool call may reach")

    def evaluate_egress(self, intent: EgressIntentView, *, config: KernelConfig):
        if intent.op != "TOOL_CALL":
            return GovDecision.ALLOW, PLUGIN_ID, "not a tool call"
        try:
            hosts = hosts_in(intent.tool_arguments)
        except ArgumentsTooLarge as exc:
            return GovDecision.BLOCK, PLUGIN_ID, f"tool call arguments are too large or too deep to judge ({exc})"
        unlisted = sorted({h for h in hosts if not host_allowed(h, self.allowed_hosts)})
        if not unlisted:
            return GovDecision.ALLOW, PLUGIN_ID, "every host of the call is on the allow-list"
        return GovDecision.BLOCK, PLUGIN_ID, f"tool call reaches {len(unlisted)} host(s) not on allowed_hosts"
