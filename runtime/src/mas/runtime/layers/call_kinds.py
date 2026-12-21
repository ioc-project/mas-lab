#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One alias table for middleware call kinds.

Plugins declare ``call_kinds`` / ``per``. Manifests write ``for`` and ``per``.
"""

from __future__ import annotations

from typing import Any

_CALL_KIND_ALIASES: dict[str, str] = {
    "llm": "llm",
    "llm_call": "llm",
    "LLM_CALL": "llm",
    "tool": "tool",
    "tool_http": "tool",
    "TOOL_HTTP": "tool",
    "send": "send",
    "SEND": "send",
    "TRANSPORT_MSG": "send",  # the wire op of a message to a peer
}


def normalize_call_kind(raw: Any) -> str:
    """Return ``llm``, ``tool``, or a lowercase leftover token."""
    token = str(raw or "").strip()
    if not token:
        return ""
    mapped = _CALL_KIND_ALIASES.get(token) or _CALL_KIND_ALIASES.get(token.lower())
    if mapped:
        return mapped
    return token.lower().replace("-", "_")


def op_kind(op: str) -> str:
    """Map an engine ``op`` (``LLM_CALL``) to a ``for`` token (``llm``)."""
    token = str(op or "").strip()
    if token == "LLM_CALL":
        return "llm"
    if token == "TOOL_CALL":
        return "tool"
    return normalize_call_kind(token)


def call_kind_matches(op: str, kinds: Any) -> bool:
    """True when *op* is in *kinds*. Empty *kinds* matches nothing.

    Undeclared steps get ``llm`` from :func:`middleware_call_kinds`, not here.
    """
    declared = normalize_call_kinds(kinds)
    if not declared:
        return False
    return op_kind(op) in declared


def normalize_call_kinds(raw: Any) -> tuple[str, ...]:
    """Canonical call kinds from a string, list, or missing value.

    An empty result means the plugin did not declare a kind. Callers
    treat that as ``llm`` (the pre-``for`` default).
    """
    if raw is None or raw == "":
        return ()
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = [raw]
    out: list[str] = []
    for item in items:
        kind = normalize_call_kind(item)
        if kind and kind not in out:
            out.append(kind)
    return tuple(out)


def as_str_list(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if str(item).strip()]
    return [str(raw)]
