#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a send API or a link declared of the ``delegation`` APIs, and the doors the send tool builds from it.

A send API plugin (``kind = send_api``) turns a tool call into a :class:`~mas.runtime.boundary.send_api.Call`; a link
(``agent_comm``) carries a message. Neither sends anything itself: the send tool does, through an API it built once
from what the class declared in ``USES``:

* ``delegation.send`` (a message nobody waits for: ``inform``, ``publish``) and ``delegation.send_wait`` (a call whose
  sender waits for the answer: ``task``, ``ask``), ``delegation.answer`` (a reply the plugin gives without sending);
* a send API also declares ``delegation.group`` (its call may go to a group: the host fans it out to the members);
* a link declares ``delegation.headers`` (it carries the marks a caller put on a message) and ``delegation.sender`` (it
  is handed the sender of the message).

A message that needs an API the plugin did not declare is refused (typed, with an ``api_refused`` event), never sent
with the part left out. A class that declares nothing at all (no ``USES``) keeps what its contract always allowed, with
one warning per class; the flags (``delegates``, ``CARRIES_SENDER``, ``CARRIES_HEADERS``) are read as before.
"""

from __future__ import annotations

import functools
import logging
from typing import Any

from mas.runtime.boundary.apis import declared_uses

logger = logging.getLogger(__name__)

#: What a send API could always do.
SEND_API_DEFAULT = frozenset({"delegation.send", "delegation.send_wait", "delegation.answer", "delegation.group"})
#: What a link could always do (sender and headers unless it said it does not).
LINK_DEFAULT = frozenset({"delegation.send", "delegation.send_wait", "delegation.answer"})
#: What a link that carries every intent declares: the message, the call, the sender and the caller's marks.
LINK_USES = frozenset({"delegation.send", "delegation.send_wait", "delegation.sender", "delegation.headers"})
#: The intents of a call whose sender waits for the answer.
WAITING_INTENTS = frozenset({"", "task", "ask"})


@functools.cache
def _class_uses(cls: type, kind: str) -> frozenset[str]:
    if getattr(cls, "USES", None) is None:
        legacy = declared_uses(cls, kind)  # the flags it still sets (warned once by ``declared_uses``)
        if kind == "send_api":
            default = SEND_API_DEFAULT
        else:
            default = LINK_DEFAULT | _link_extras(cls)
        logger.warning(
            "%s declares no USES: it keeps the delegation APIs its contract always allowed; add USES = "
            "frozenset({...})",
            cls.__name__,
        )
        return default | legacy
    return declared_uses(cls, kind)


def _link_extras(cls: type) -> frozenset[str]:
    extras: set[str] = set()
    if getattr(cls, "CARRIES_SENDER", True) is not False:
        extras.add("delegation.sender")
    if getattr(cls, "CARRIES_HEADERS", True) is not False:
        extras.add("delegation.headers")
    return frozenset(extras)


def send_api_uses(plugin: Any) -> frozenset[str]:
    """The delegation APIs a send API plugin declared."""
    return _class_uses(type(plugin), "send_api")


def link_uses(link: Any) -> frozenset[str]:
    """The delegation APIs a link declared: a stack or a layer says it (``uses()``), a link says it in ``USES``."""
    hook = getattr(link, "uses", None)
    if callable(hook):
        return frozenset(hook())
    return _class_uses(type(link), "agent_comm")


def class_link_uses(cls: type) -> frozenset[str]:
    """The delegation APIs the class of a link or a bottom layer declared."""
    return _class_uses(cls, "agent_comm")
