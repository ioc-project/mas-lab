#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""post, reply, read_inbox, peek_inbox. Post groups are the ones the agent's spec lists, never discovery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mas.library.standard.lib.comm.message import message_envelope
from mas.runtime.boundary.activation import split_fields
from mas.runtime.boundary.agentcomm.protocol import AgentCommError, inbound_send
from mas.runtime.system_plugins import CallContext, InstanceSystemPlugin, SessionContext, UnknownSystemToolError

_POST = {
    "name": "post",
    "description": "Publish text to a declared group.",
    "parameters": {
        "type": "object",
        "properties": {
            "group": {"type": "string"},
            "text": {"type": "string"},
            "fields": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["group", "text"],
    },
}
_REPLY = {
    "name": "reply",
    "description": "Answer the message this turn is handling.",
    "parameters": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
}
_READ = {
    "name": "read_inbox",
    "description": "Take up to n waiting messages out of the inbox.",
    "parameters": {
        "type": "object",
        "properties": {"n": {"type": "integer", "minimum": 1, "default": 1}},
    },
}
_PEEK = {
    "name": "peek_inbox",
    "description": "Look at waiting messages without taking them.",
    "parameters": {"type": "object", "properties": {}},
}


class InboxTools:
    """The four inbox tools. ``read_inbox`` and ``peek_inbox`` are listed only for the tool plugin."""

    def __init__(
        self,
        *,
        host: Any = None,
        comm: Any = None,
        groups: Mapping[str, Sequence[str]] | None = None,
        tool_reads: bool = False,
        agent_id: str = "",
        session_id: str = "",
    ) -> None:
        self._host = host
        self._comm = comm
        self._members = _members_of(groups)
        self._tool_reads = tool_reads
        self._agent_id = str(agent_id or "")
        self._session_id = str(session_id or "")

    def configure(
        self,
        *,
        host: Any = None,
        comm: Any = None,
        groups: Mapping[str, Sequence[str]] | None = None,
        tool_reads: bool = False,
        agent_id: str = "",
        session_id: str = "",
    ) -> None:
        if host is not None:
            self._host = host
        if comm is not None:
            self._comm = comm
        if groups is not None:
            self._members = _members_of(groups)
        self._tool_reads = bool(tool_reads)
        if agent_id:
            self._agent_id = str(agent_id)
        if session_id:
            self._session_id = str(session_id)

    def _groups(self) -> dict[str, list[str]]:
        """The groups this agent may post to, with their members: its ``communication.groups`` that it belongs to.

        These are the groups a send to the same name reaches (``mas-ctl`` writes them from the topology and
        ``spec.agency.groups``).
        """
        return {g: m for g, m in self._members.items() if self._agent_id in m}

    def on_collect_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        del ctx
        tools = [dict(_POST), dict(_REPLY)]
        if self._tool_reads:
            tools.extend((dict(_READ), dict(_PEEK)))
        return tools

    def offers(self, tool_name: str) -> bool:
        names = {"post", "reply"}
        if self._tool_reads:
            names.update({"read_inbox", "peek_inbox"})
        return tool_name in names

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> str:
        return self.call(tool_name, arguments, ctx=kwargs.get("ctx"))

    def _attach(self, ctx: Any) -> None:
        if ctx is None:
            return
        comm = getattr(ctx, "agent_comm", None)
        if comm is not None:
            self._comm = comm
        if not self._agent_id:
            self._agent_id = str(getattr(ctx, "agent_id", "") or "")
        if comm is not None:
            owned = getattr(comm, "inbox", None)
            host = owned(self._agent_id) if callable(owned) else getattr(comm, "_host", None)
            if host is not None:
                self._host = host
        if not self._session_id:
            self._session_id = str(getattr(ctx, "session_id", "") or "")

    def call(self, tool_name: str, arguments: Mapping[str, Any] | None, *, ctx: Any = None) -> str:
        self._attach(ctx)
        args = dict(arguments or {})
        if tool_name == "post":
            return self._post(args)
        if tool_name == "reply":
            return self._reply(args)
        if tool_name == "read_inbox":
            return self._read(int(args.get("n") or 1))
        if tool_name == "peek_inbox":
            return self._peek()
        raise UnknownSystemToolError(tool_name)

    def _post(self, args: dict[str, Any]) -> str:
        group = str(args.get("group") or "").strip()
        text = args.get("text")
        if not group:
            return "[post] missing group"
        if not isinstance(text, str) or not text.strip():
            return "[post] message must be a string"
        members = self._groups().get(group)
        if members is None:
            raise AgentCommError(f"group {group!r} is not declared")
        raw_fields = args.get("fields") or {}
        if not isinstance(raw_fields, dict):
            return "[post] fields must be an object"
        kept, _ignored = split_fields({str(k): str(v) for k, v in raw_fields.items() if str(k).startswith("x.")})
        host = self._host
        if host is None:
            raise AgentCommError("post has no inbox")
        session = self._session_id or (getattr(inbound_send(), "session", "") or "")
        refused: list[str] = []
        owned = getattr(self._comm, "inbox", None)
        for member in members:
            if member == self._agent_id:
                continue
            target = (owned(member) if callable(owned) else None) or host  # each member's own inbox
            env, _ = message_envelope(
                sender=self._agent_id,
                recipient=member,
                body=text,
                session=session,
                intent="publish",
                channel=group,
                fields=kept,
            )
            try:
                target.put(env)
            except AgentCommError as exc:  # one member refusing must not hide the message from the others
                refused.append(f"{member}: {exc}")
        if refused:
            raise AgentCommError(f"group {group!r}: delivered to the others; refused by " + "; ".join(refused))
        return f"posted to {group}"

    def _reply(self, args: dict[str, Any]) -> str:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            return "[reply] message must be a string"
        rec = inbound_send()
        dest = str(getattr(rec, "reply_to", "") or getattr(rec, "sender", "") or "")
        if not dest:
            return "[reply] no message to answer"
        comm = self._comm
        if comm is None:
            raise AgentCommError("reply has no link")
        from mas.runtime.boundary.agentcomm.protocol import SendContext

        answered = str(getattr(rec, "id", "") or "")
        return comm.send(
            dest,
            text,
            context=SendContext(intent="inform", fields={"in_reply_to": answered} if answered else {}),
        )

    def _read(self, n: int) -> str:
        host = self._host
        if host is None:
            raise AgentCommError("read_inbox has no inbox")
        session = self._session_id
        agent = self._agent_id
        return host.read(session, agent, max(1, n))

    def _peek(self) -> str:
        host = self._host
        if host is None:
            raise AgentCommError("peek_inbox has no inbox")
        return host.peek(self._session_id, self._agent_id)


def _members_of(groups: Mapping[str, Sequence[str]] | None) -> dict[str, list[str]]:
    return {str(g): [str(m) for m in members] for g, members in (groups or {}).items() if str(g).strip()}


_QUEUEING = frozenset({"inbox", "hybrid", "tool"})


def _activation_type(spec: Mapping[str, Any]) -> str:
    raw = spec.get("activation") if isinstance(spec, Mapping) else None
    if isinstance(raw, Mapping):
        raw = raw.get("type")
    return str(raw or "").strip()


class InboxPlugin(InstanceSystemPlugin):
    """System plugin for post, reply, read_inbox, and peek_inbox."""

    name = "inbox"

    @classmethod
    def should_load(cls, spec: Mapping[str, Any], settings: Mapping[str, Any], *, session: SessionContext) -> bool:
        """Off unless the agent names an activation plugin that queues messages for the model to see."""
        del settings, session
        return _activation_type(spec) in _QUEUEING

    def make_instance(self, session: SessionContext | None) -> InboxTools:
        spec = dict(session.spec) if session is not None else {}
        communication = spec.get("communication")
        groups = communication.get("groups") if isinstance(communication, Mapping) else None
        return InboxTools(
            groups=groups if isinstance(groups, Mapping) else None,
            tool_reads=_activation_type(spec) == "tool",
            agent_id=str(getattr(session, "agent_id", "") or "") if session else "",
            session_id=str(getattr(session, "session_id", "") or "") if session else "",
        )

    def claims(self, tool: str, *, state: object, ctx: Any | None = None) -> bool:
        return isinstance(state, InboxTools) and state.offers(tool)

    async def acall(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        state: object,
        context: CallContext,
    ) -> Any:
        if not isinstance(state, InboxTools) or not state.offers(tool):
            raise UnknownSystemToolError(tool)
        return state.call(tool, dict(args), ctx=context.ctx)
