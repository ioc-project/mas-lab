#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Delegation vocabulary: the ``delegate_to_*`` tool names, the send intents, how a spec declares its peers, and the
DelegationContract the delegation plugin implements."""

from __future__ import annotations

from typing import Any, Protocol

DELEGATE_TOOL_PREFIX = "delegate_to_"


SEND_TOOL_NAME = "send"


INTENT_HEADER = "mas.intent"


SEND_INTENTS = frozenset({"task", "inform", "ask", "steer", "publish"})


SEND_SEMANTICS = {
    "concept": "agent_comm",
    "op": "send",
    "subject_arg": "target",
    "intent_arg": "intent",
}


def _spec(manifest: dict | None) -> dict[str, Any]:
    return (manifest or {}).get("spec") or {}


def delegation_style(manifest: dict | None) -> str:
    """Extract delegation_style from manifest behavior settings.

    Returns:
        The delegation style ('typed', 'none', etc.). Defaults to 'typed'.
        Current OSS supports only 'typed' (delegate_to_<id> tools).
    """
    spec = _spec(manifest)
    behavior = spec.get("behavior")
    if isinstance(behavior, dict):
        raw = behavior.get("delegation_style")
        if isinstance(raw, str) and raw.strip():
            return raw.strip().lower()
    return "typed"


def _name(value: object) -> str:
    return str(value or "").strip()


def communication_peers(manifest: dict | None) -> list[dict[str, Any]] | None:
    """This agent's peers as ``spec.communication.peers`` declares them, or ``None`` when it declares none.

    Each entry is ``{id, enabled?, disabled_by?, delegate?}``; a bare string is an enabled peer that is delegated
    to. ``delegate: false`` keeps the peer reachable (send, governance) but never a delegation target.
    mas-ctl writes this list from the MAS manifest, so an agent run alone sees only its own next hops. A peer
    is declared whether or not it is currently available.
    """
    spec = (manifest or {}).get("spec") if isinstance(manifest, dict) else None
    communication = spec.get("communication") if isinstance(spec, dict) else None
    peers = communication.get("peers") if isinstance(communication, dict) else None
    if not isinstance(peers, list):
        return None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for peer in peers:
        entry = {"id": peer} if isinstance(peer, str) else peer
        name = _name(entry.get("id")) if isinstance(entry, dict) else ""
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({**entry, "id": name})
    return out


def unavailable_peers(spec: dict | None) -> frozenset[str]:
    """Declared peers a layer or an operator took away in this spec (``enabled: false``)."""
    peers = communication_peers({"spec": spec or {}}) or []
    return frozenset(str(p["id"]) for p in peers if p.get("enabled") is False)


def reachable_peers(manifest: dict | None, *, agent_id: str | None = None) -> list[str]:
    """Every peer this agent declares in ``spec.communication.peers`` (``delegate: false`` ones too), self excluded."""
    return [str(p["id"]) for p in communication_peers(manifest) or [] if p["id"] != _name(agent_id)]


def delegate_tool_name(agent_id: str) -> str:
    return f"{DELEGATE_TOOL_PREFIX}{agent_id}"


def parse_delegate_tool_name(tool_name: str) -> str | None:
    if not tool_name.startswith(DELEGATE_TOOL_PREFIX):
        return None
    target = tool_name[len(DELEGATE_TOOL_PREFIX) :].strip()
    return target or None


class DelegationContract(Protocol):
    """Execute peer delegation tools surfaced by MAS ``workflow.delegates_to``."""

    def is_delegate_tool(self, tool_name: str) -> bool: ...

    def collect_openai_tools(
        self,
        manifest: dict[str, Any] | None,
        *,
        agent_id: str | None = None,
        peer_descriptions: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """The OpenAI ``tools`` the plugin's send APIs offer this agent: the runtime lists, the plugin decides."""
        ...

    async def adelegate(
        self,
        target_agent_id: str,
        task: str,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        context_id: str = "",
    ) -> str: ...

    async def acall_delegate_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        *,
        correlation_id: int = 0,
        caller_call_id: str = "",
        ctx: Any = None,
    ) -> str: ...
