#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Delegation policy: which ``delegate_to_*`` tools the model is shown, and the delegation targets of an agent."""

from __future__ import annotations

from mas.runtime.contracts.delegation import communication_peers, delegation_style


def advertise_delegate_tools(manifest: dict | None) -> bool:
    """False when the model must not see ``delegate_to_*`` tools.

    ``behavior.delegation_style: none`` is the one switch. Topology still
    lists peers and the send path still runs.
    """
    return uses_llm_peer_delegation(manifest)


def uses_llm_peer_delegation(manifest: dict | None) -> bool:
    """Check if the manifest enables LLM-driven peer delegation.

    Delegation is enabled when behavior.delegation_style is 'typed'.
    Delegation enablement is capability-driven (behavior.delegation_style).

    Returns:
        True if typed delegation tools should be exposed, False otherwise.
    """
    # Current OSS supports typed delegate_to_<id> tools only.
    return delegation_style(manifest) == "typed"


def peer_unavailable_observation(peer: str, allowed: list[str]) -> str:
    names = ", ".join(allowed) if allowed else "(none)"
    return f"Peer {peer!r} is declared but unavailable right now. Do not send to it. Available peers: {names}."


def delegation_targets(manifest: dict | None, *, agent_id: str | None = None) -> list[str]:
    """Leftover ``delegate_to_*`` names this agent offers, and the next hop a pattern picks.

    That is this agent's ``spec.communication.peers`` without the ``delegate: false`` ones (those are reachable,
    see :func:`reachable_peers`, but never a delegation target), declared whether or not a peer is currently
    available. An agent that declares none has no next hop (and a pattern that sends itself has none). Send
    still delivers if called.

    ``behavior.delegation_style`` does not change this list. It only decides
    whether the model is shown the tools (see ``advertise_delegate_tools``).
    """
    peers = communication_peers(manifest) or []
    return [
        str(peer["id"])
        for peer in peers
        if peer["id"] != str(agent_id or "").strip() and peer.get("delegate") is not False
    ]
