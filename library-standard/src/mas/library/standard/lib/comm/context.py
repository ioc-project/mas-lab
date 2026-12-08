#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Context ids: the activation token of a turn.

An agent runs one turn at a time in each context id; turns in different contexts run side by side, as two users
of one agent would. The empty id is the agent's default context.

A delegation (intent ``task``: the peer does the work and answers) opens a context of its own for the peer, so a
moderator can hand work to five agents at once, and a delegation that comes back to its starter lands in a new
context instead of the one that waits. Every other intent (``ask``, ``inform``, ``publish``) keeps the sender's
context. The id is derived from the sender's context, the sender and the recipient, so it is the same each time
the same agent delegates to the same peer from the same context: the peer carries on one conversation.
"""

from __future__ import annotations

import hashlib

from mas.runtime.boundary.agentcomm.protocol import current_context

DELEGATION_INTENTS = frozenset({"", "task"})


def mint_context(parent: str, sender: str, recipient: str) -> str:
    """The context a delegation from ``sender`` (running in ``parent``) opens at ``recipient``."""
    digest = hashlib.sha256(f"{parent}\x1f{sender}\x1f{recipient}".encode()).hexdigest()[:12]
    return f"ctx-{digest}"


def outgoing_context(explicit: str, sender: str, recipient: str, intent: str) -> str:
    """The context id a send carries. One a caller set stays; else a delegation mints and the rest keep."""
    if explicit:
        return str(explicit)
    own = current_context()
    if sender and intent in DELEGATION_INTENTS:
        return mint_context(own, str(sender), str(recipient))
    return own
