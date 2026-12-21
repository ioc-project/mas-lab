#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Context ids: the activation token of a turn.

An agent runs one turn at a time in each context id; turns in different contexts run side by side, as two users
of one agent would. The empty id is the agent's default context.

A delegation (intent ``task``: the peer does the work and answers) opens a context of its own for the peer, so a
moderator can hand work to five agents at once, and a delegation that comes back to its starter lands in a new
context instead of the one that waits. Every other intent (``ask``, ``inform``, ``publish``) keeps the sender's
context. The id is derived from the sender's context and session, the sender and the recipient, so it is the same
each time the same agent delegates to the same peer from the same context and session (the peer carries on one
conversation), and never the same for two sessions.
"""

from __future__ import annotations

import hashlib
import json

from mas.runtime.boundary.agentcomm.protocol import current_context, current_session

DELEGATION_INTENTS = frozenset({"", "task"})


def mint_context(parent: str, session: str, sender: str, recipient: str) -> str:
    """The context a delegation from ``sender`` opens at ``recipient``, from ``parent`` context in ``session``.

    Two things are promised, and the agent_comm kit asks both of every link (AC-19, AC-20):

    - continuity: the same four names always give the same context, so an agent that asks the same peer again from
      the same session and context carries on one conversation;
    - isolation: two different quadruples give two different contexts, so two sessions, two parent contexts, two
      senders or two recipients never meet in one context of a peer.

    The names are written as a JSON list before they are hashed, so no choice of names makes two quadruples one text;
    the digest is 128 bits.
    """
    blob = json.dumps(["mas.context.v2", parent, session, sender, recipient], separators=(",", ":"), ensure_ascii=True)
    return f"ctx-{hashlib.sha256(blob.encode('ascii')).hexdigest()[:32]}"


def outgoing_context(explicit: str, sender: str, recipient: str, intent: str) -> str:
    """The context id a send carries. One a caller set stays; else a delegation mints and the rest keep.

    A delegation always mints from the session of the turn as well as its context, so two sessions never open the
    same context at a peer that keeps its conversations by context id alone, as a peer on another host does.
    """
    if explicit:
        return str(explicit)
    own = current_context()
    if sender and intent in DELEGATION_INTENTS:
        return mint_context(own, current_session(), str(sender), str(recipient))
    return own
