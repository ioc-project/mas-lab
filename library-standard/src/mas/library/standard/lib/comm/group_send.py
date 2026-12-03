#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A send to a group name: who receives it, and the replies of all of them.

``send`` asks :class:`GroupSend` and does nothing else about groups. An agent's spec lists the groups it can
address (``spec.communication.groups``, written by ``mas-ctl``) and, for each, its address policy
(``spec.communication.address``), which names a ``comm_pattern`` plugin: ``all`` (the default) or ``round_robin``.
The members are read from the running spec at send time: a member that is not a declared peer, or that
``disable_peer`` took away, is skipped.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from mas.library.standard.lib.comm_pattern import CommPatternError, build_pattern, policy_deadline
from mas.runtime.boundary.agentcomm.protocol import Declined, PeerBusy
from mas.runtime.boundary.delegation.policy import reachable_peers, unavailable_peers

FAILED = "[send]"


class GroupSend:
    """One per session. ``sent`` counts the sends to each group so far; the checkpoint carries it."""

    def __init__(self) -> None:
        self.sent: dict[str, int] = {}

    def reset(self) -> None:
        self.sent.clear()

    def restore(self, sent: Mapping[str, Any] | None) -> None:
        self.sent = {str(g): n for g, n in (sent or {}).items() if isinstance(n, int) and not isinstance(n, bool)}

    @staticmethod
    def members(spec: Mapping[str, Any], name: str) -> list[str] | None:
        """The members of group ``name`` the agent can reach now; ``None`` when ``name`` is no group of its own."""
        communication = spec.get("communication")
        groups = communication.get("groups") if isinstance(communication, Mapping) else None
        declared = groups.get(name) if isinstance(groups, Mapping) else None
        if not isinstance(declared, list) or not declared:
            return None
        usable = set(reachable_peers({"spec": dict(spec)})) - unavailable_peers(dict(spec))
        return [m for m in map(str, declared) if m in usable]

    async def send(
        self,
        name: str,
        members: list[str],
        spec: Mapping[str, Any],
        send_one: Callable[[str], Awaitable[str]],
        *,
        key: str,
    ) -> str:
        """Send to the members the sender's pattern picks, all at once; one ``[member] reply`` line each.

        Each member of the expected set gets one line, in group order: its reply, ``dropped``, ``[send] declined:
        <reason>`` (its receive API refused), ``[send] no answer within Ns`` (the policy's ``deadline_s`` passed) or
        ``[send] failed: ...``. If the caller is cancelled, every other send is cancelled before this returns.
        """
        if not members:
            return f"{FAILED} group {name!r} has no available member"
        communication = spec.get("communication")
        table = communication.get("address") if isinstance(communication, Mapping) else None
        policy = table.get(name) if isinstance(table, Mapping) else None
        try:
            deadline = policy_deadline(policy)
            pattern, seed = build_pattern(policy)
            chosen = pattern.select(members, key=key, state={"sent": self.sent.get(name, 0)}, seed=seed).members
        except CommPatternError as exc:
            return f"{FAILED} group {name!r}: {exc}"
        self.sent[name] = self.sent.get(name, 0) + 1

        async def one(member: str) -> str:
            try:
                return await asyncio.wait_for(send_one(member), deadline)
            except TimeoutError as exc:
                return f"{FAILED} no answer within {deadline:g}s" if deadline else f"{FAILED} failed: {exc}"
            except Declined as exc:
                return f"{FAILED} failed: {exc}" if isinstance(exc, PeerBusy) else f"{FAILED} declined: {exc.reason}"
            except Exception as exc:  # one member's failure is its own line, not the group's
                return f"{FAILED} failed: {exc}"

        tasks = [asyncio.ensure_future(one(m)) for m in chosen]
        try:
            replies = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return "\n".join(f"[{member}] {reply}" for member, reply in zip(chosen, replies, strict=True))
