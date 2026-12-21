#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Built-in send APIs: ``delegate_to`` (one tool per peer, a call), ``send`` (one tool for every address),
``send_to`` (one ``send_to_<id>`` tool per address), ``roster`` (a tool that lists the addresses) and ``reply``
(a tool that answers the user, from any turn, including one a message started)."""

from __future__ import annotations

from collections.abc import Mapping
from fnmatch import fnmatchcase
from typing import Any, ClassVar

from mas.library.standard.lib.comm.delegation_policy import advertise_delegate_tools
from mas.library.standard.lib.send_api import SendBase
from mas.runtime.contracts.delegation import (
    SEND_INTENTS,
    SEND_SEMANTICS,
    SEND_TOOL_NAME,
    communication_peers,
    delegate_tool_name,
    parse_delegate_tool_name,
)
from mas.runtime.contracts.send_api import ONLY, SENDER, AddressView, Call, SendApiError

_DELEGATE_PARAMS = {
    "type": "object",
    "properties": {
        "task": {"type": "string", "description": "Task for the delegate agent."},
        "context_id": {
            "type": "string",
            "description": (
                "Optional: continue a specific prior working-memory context with this "
                "peer instead of the current session's default one — e.g. to run two "
                "independent conversations with the same specialist in one session. "
                "Omit to use the session's default context for this peer."
            ),
        },
    },
    "required": ["task"],
}
_DEFAULT_INTENTS = ("task", "inform", "publish")
SEND_TO_PREFIX = "send_to_"
ROSTER_TOOL_NAME = "list_addresses"
REPLY_TOOL_NAME = "reply"
USER_ADDRESS = "user"  # the run's own mailbox: what the user (or the run's starter) reads
USER_PREFIX = "user:"  # one user among several on a multiparty channel: ``user:<id>``


def is_user_address(address: str) -> bool:
    return address == USER_ADDRESS or address.startswith(USER_PREFIX)


def _roster_lines(view: AddressView) -> list[str]:
    return [f"{a}: {view.descriptions[a]}" if a in view.descriptions else a for a in view.addresses]


class DelegateTo(SendBase):
    """One ``delegate_to_<id>`` tool per peer. The intent is ``task``: the peer runs the work in a context of its
    own and answers, as a call does. The model chooses neither the intent nor a context."""

    kind: ClassVar[str] = "delegate_to"
    # a task: its caller waits for the answer; a group name is an address too
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.send_wait", "delegation.group"})
    allowed: ClassVar[frozenset[str]] = frozenset({"listed"})

    def __post_init__(self) -> None:
        super().__post_init__()
        self.listed = self.params.get("listed", True)
        if not isinstance(self.listed, bool):
            raise SendApiError("api 'delegate_to': listed is true or false")

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        self.remember(view)
        if not self.listed or not advertise_delegate_tools(dict(manifest or {})):
            return []
        not_delegated = {
            str(p["id"]) for p in communication_peers(dict(manifest or {})) or [] if p.get("delegate") is False
        }
        return [
            {
                "name": delegate_tool_name(peer),
                "description": view.descriptions.get(peer) or f"Delegate a sub-task to agent {peer}.",
                "parameters": _DELEGATE_PARAMS,
                "semantics": dict(SEND_SEMANTICS),
            }
            for peer in view.peers
            if peer not in not_delegated and self._peer_ok(peer)
        ]

    def owns(self, name: str) -> bool:
        return parse_delegate_tool_name(name) is not None

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        extra = [key for key in ("target", "intent") if key in arguments]
        if extra:
            return f"[send] extra arguments {extra} not allowed on {name!r}"
        raw = arguments.get("task")
        if raw is not None and not isinstance(raw, str):
            return "[send] message must be a string"
        target = parse_delegate_tool_name(name) or ""
        if not self._peer_ok(target) or (target in self._known_groups and not self._group_ok(target)):
            return f"[send] {target!r} is not an address this send API offers"
        return Call(target, str(raw or "").strip(), "task")


class Send(SendBase):
    """One ``send(to, message, intent)`` tool whose ``to`` is any address of the view: a peer or a group.

    ``intents`` (default ``task``, ``inform``, ``publish``) are the ones the model may choose. ``name`` is the tool
    name (default ``send``; two ``send`` entries need two names). ``roster`` is ``auto`` (the default: ``inline`` up to
    ``spec.communication.roster_inline_max`` declared addresses, ``tool`` above it, with the ``roster`` entry added
    when none is listed; resolved when the send APIs are built), ``inline`` (the addresses are in the tool
    description), ``tool`` (the model gets them from a ``roster`` tool, for a large MAS) or ``none`` (no list: the
    model learns the addresses from its task).
    ``mode`` says how a send moves the token: ``marker`` (the default) allows informational sends, the tool has an
    ``end`` option, and only a send with ``end`` passes the token; ``pass`` means every send passes the token and the
    model sets nothing (a delegation, intent ``task``, waits for its answer and passes nothing).

    An entry keeps, from the last ``tools`` or ``select`` call, whether the tool it offered has an ``end`` option, and
    the addresses of the view it was shown; ``resolve`` reads both. An entry therefore belongs to one agent (the
    engine builds entries per agent); one instance shown the views of several agents judges a call by the last. Before
    any ``tools`` call ``resolve`` does not know whether ``end`` is offered: it honours ``end`` and judges an address
    by ``peers`` or ``groups``, whichever lets it through (permissive, not an error).
    """

    # whether the tool, as last offered, has an ``end`` option; None until ``tools`` ran (declared once, here)
    _end_declared: bool | None = None

    kind: ClassVar[str] = "send"
    # the model chooses the intent: a call that waits (task, ask) or a message nobody waits for (inform, publish)
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.send", "delegation.send_wait", "delegation.group"})
    allowed: ClassVar[frozenset[str]] = frozenset({"intents", "name", "roster", "mode"})

    def __post_init__(self) -> None:
        super().__post_init__()
        intents = self.params.get("intents", _DEFAULT_INTENTS)
        if not isinstance(intents, (list, tuple)) or not intents or not set(map(str, intents)) <= SEND_INTENTS:
            raise SendApiError(f"api 'send': intents is a non-empty list of {sorted(SEND_INTENTS)}")
        self.intents = tuple(map(str, intents))
        self.tool_name = str(self.params.get("name") or SEND_TOOL_NAME)
        self.mode = str(self.params.get("mode", "marker"))
        if self.mode not in {"pass", "marker"}:
            raise SendApiError("api 'send': mode is 'pass' or 'marker'")
        self.roster = str(self.params.get("roster", "inline"))  # ``auto`` is resolved by ``build_send_api``
        if self.roster not in {"inline", "tool", "none"}:
            raise SendApiError("api 'send': roster is 'inline', 'tool' or 'none'")

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        view = self.select(view)
        if not view.addresses:
            return []
        inline = self.roster == "inline"
        one = len(view.addresses) == 1
        listing = {
            "inline": "Addresses: " + "; ".join(_roster_lines(view)),
            "tool": f"Addresses: see {ROSTER_TOOL_NAME}.",
            "none": "",
        }[self.roster]
        sends = "'inform' and 'publish' deliver without waiting for work. "
        properties: dict[str, Any] = {
            "to": {"type": "string", **({"enum": list(view.addresses)} if inline else {})},
            "message": {"type": "string"},
            "intent": {"type": "string", "enum": list(self.intents), "default": self.intents[0]},
        }
        required = ["message"] if one else ["to", "message"]
        if ((manifest or {}).get("spec") or {}).get("turn_end") is not None:  # the agent's turns end by a token
            if self.mode == "pass":
                sends = "'inform' and 'publish' pass the token to the receiver and end your turn. "
            else:
                sends = (
                    "'inform' and 'publish' deliver without waiting for work; your turn goes on. "
                    "With end true the send passes the token and ends your turn: `message` may then be empty. "
                )
                properties["end"] = {
                    "type": "boolean",
                    "default": False,
                    "description": "true: this send is your last act of the turn: it passes the token to "
                    "the receiver and ends your turn. false: it only informs and your turn goes on.",
                }
            required = (["message"] if self.mode == "pass" else []) if one else ["to", "message"]
        self._end_declared = "end" in properties
        return [
            {
                "name": self.tool_name,
                "description": (
                    "Send a message to a peer or to a group (with one address, `to` is optional). "
                    "intent 'task' hands over work and returns the answer, " + sends + listing
                ).strip(),
                "parameters": {"type": "object", "properties": properties, "required": required},
                "semantics": {**SEND_SEMANTICS, "subject_arg": "to"},
            }
        ]

    def owns(self, name: str) -> bool:
        return name == self.tool_name

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        message = arguments.get("message")
        if message is not None and not isinstance(message, str):
            return "[send] message must be a string"
        # declared, or not known yet (no ``tools`` call so far): ``end`` is honoured; known undeclared: ignored
        end = arguments.get("end", False) if self._end_declared is not False else False
        if not isinstance(end, bool):
            return "[send] end is true or false"
        end = end or self.mode == "pass"  # ``pass``: the end flag is always set
        default = "inform" if end and "inform" in self.intents else self.intents[0]
        intent = str(arguments.get("intent") or default).strip().lower()
        if intent not in self.intents:
            return f"[send] intent {intent!r} is not offered here"
        if end and intent == "task":  # a delegation waits for its answer: it is not a termination
            if self.mode == "marker":
                return "[send] a task waits for its answer and does not pass the token"
            end = False
        service = str(arguments.get("service") or "").strip()
        target = str(arguments.get("to") or "").strip()
        if not target:  # a point-to-point view: the socket is bound to its one address
            return Call(ONLY, str(message or "").strip(), intent, end, service)
        if not self.selects(target):
            return f"[send] {target!r} is not an address this send API offers"
        return Call(target, str(message or "").strip(), intent, end, service)


class SendTo(SendBase):
    """One ``send_to_<id>`` tool per address: the model picks a tool, never an address. ``intent`` (default ``task``)
    is fixed per entry."""

    kind: ClassVar[str] = "send_to"
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.send", "delegation.send_wait", "delegation.group"})
    allowed: ClassVar[frozenset[str]] = frozenset({"intent"})

    def __post_init__(self) -> None:
        super().__post_init__()
        self.intent = str(self.params.get("intent", "task"))
        if self.intent not in SEND_INTENTS:
            raise SendApiError(f"api 'send_to': intent is one of {sorted(SEND_INTENTS)}")

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        return [
            {
                "name": f"{SEND_TO_PREFIX}{address}",
                "description": f"Send a message to {address} (intent {self.intent})."
                + (f" {view.descriptions[address]}" if address in view.descriptions else ""),
                "parameters": {
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
                "semantics": dict(SEND_SEMANTICS),
            }
            for address in self.select(view).addresses
        ]

    def owns(self, name: str) -> bool:
        return name.startswith(SEND_TO_PREFIX) and len(name) > len(SEND_TO_PREFIX)

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        message = arguments.get("message")
        if message is not None and not isinstance(message, str):
            return "[send] message must be a string"
        target = name[len(SEND_TO_PREFIX) :]
        if not self.selects(target):
            return f"[send] {target!r} is not an address this send API offers"
        return Call(target, str(message or "").strip(), self.intent)


class Roster(SendBase):
    """A ``list_addresses`` tool: the addresses the agent can send to now, with their descriptions. ``match`` (a
    ``*`` pattern) narrows the list. Reads the live view, so subagents appear as they are created."""

    kind: ClassVar[str] = "roster"
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.answer"})  # it answers from the view, and sends nothing

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        return [
            {
                "name": ROSTER_TOOL_NAME,
                "description": "List the addresses (peers, groups, subagents) you can send to now.",
                "parameters": {
                    "type": "object",
                    "properties": {"match": {"type": "string", "description": "Optional * pattern."}},
                },
                "semantics": dict(SEND_SEMANTICS),
            }
        ]

    def owns(self, name: str) -> bool:
        return name == ROSTER_TOOL_NAME

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        return "[send] roster reads the view"

    def answer(self, name: str, arguments: Mapping[str, Any], view: AddressView) -> str | None:
        shown = self.select(view)
        match = str(arguments.get("match") or "*")
        lines = [line for a, line in zip(shown.addresses, _roster_lines(shown), strict=True) if fnmatchcase(a, match)]
        return "\n".join(lines) or "(no address)"


class Reply(SendBase):
    """A ``reply(message)`` tool: answer whoever sent the message that started this turn, with no address to give
    (a socket bound to its sender); with ``to: [user]`` it always answers the run's user, whoever started the turn.
    A user over a multiparty channel is answered at their own address; a turn nobody
    started with a message answers the run's mailbox. A turn a message started has no caller waiting, so this is how a
    multi-turn run reports its result. A reply ends the turn: with a ``turn_end``, the turn makes no other call.
    """

    kind: ClassVar[str] = "reply"
    USES: ClassVar[frozenset[str]] = frozenset({"delegation.send"})  # a reply is a message nobody waits for
    allowed: ClassVar[frozenset[str]] = frozenset({"to"})
    standalone: ClassVar[bool] = True

    def __post_init__(self) -> None:
        super().__post_init__()
        to = self.params.get("to")
        self.patterns = None if to is None else tuple(map(str, to)) if isinstance(to, (list, tuple)) else (str(to),)
        if self.patterns not in (None, (USER_ADDRESS,)):
            raise SendApiError("api 'reply': `to` is absent (answer the sender) or [user] (answer the run's user)")

    def tools(self, view: AddressView, manifest: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        return [
            {
                "name": REPLY_TOOL_NAME,
                "description": "Answer the sender of the message you are working on (the result or a progress report).",
                "parameters": {
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
                "semantics": dict(SEND_SEMANTICS),
            }
        ]

    def owns(self, name: str) -> bool:
        return name == REPLY_TOOL_NAME

    def resolve(self, name: str, arguments: Mapping[str, Any]) -> Call | str:
        message = arguments.get("message")
        if not isinstance(message, str) or not message.strip():
            return "[reply] message must be a non-empty string"
        return Call(USER_ADDRESS if self.patterns else SENDER, message.strip(), "publish", True)
