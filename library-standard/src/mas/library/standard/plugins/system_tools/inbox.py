#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""reply, read_inbox, peek_inbox: what an agent does with its own inbox. A message to a group is a ``send``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mas.runtime.boundary.agentcomm.protocol import AgentCommError, inbound_send
from mas.runtime.system_plugins import CallContext, InstanceSystemPlugin, SessionContext, UnknownSystemToolError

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
    """The three inbox tools. ``read_inbox`` and ``peek_inbox`` are listed only for the tool plugin."""

    def __init__(
        self,
        *,
        host: Any = None,
        comm: Any = None,
        tool_reads: bool = False,
        agent_id: str = "",
        session_id: str = "",
    ) -> None:
        self._host = host
        self._comm = comm
        self._tool_reads = tool_reads
        self._agent_id = str(agent_id or "")
        self._session_id = str(session_id or "")

    def configure(
        self,
        *,
        host: Any = None,
        comm: Any = None,
        tool_reads: bool = False,
        agent_id: str = "",
        session_id: str = "",
    ) -> None:
        if host is not None:
            self._host = host
        if comm is not None:
            self._comm = comm
        self._tool_reads = bool(tool_reads)
        if agent_id:
            self._agent_id = str(agent_id)
        if session_id:
            self._session_id = str(session_id)

    def on_collect_tools(self, *, ctx: Any = None) -> list[dict[str, Any]]:
        del ctx
        tools = [dict(_REPLY)]
        if self._tool_reads:
            tools.extend((dict(_READ), dict(_PEEK)))
        return tools

    def offers(self, tool_name: str) -> bool:
        names = {"reply"}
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
        if tool_name == "reply":
            return self._reply(args)
        if tool_name == "read_inbox":
            return self._read(int(args.get("n") or 1))
        if tool_name == "peek_inbox":
            return self._peek()
        raise UnknownSystemToolError(tool_name)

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


_QUEUEING = frozenset({"inbox", "hybrid", "tool", "priority"})


def _receive_type(spec: Mapping[str, Any]) -> str:
    communication = spec.get("communication") if isinstance(spec, Mapping) else None
    raw = communication.get("receive_api") if isinstance(communication, Mapping) else None
    if isinstance(raw, Mapping):
        raw = raw.get("type")
    return str(raw or "").strip()


class InboxPlugin(InstanceSystemPlugin):
    """System plugin for reply, read_inbox, and peek_inbox."""

    name = "inbox"

    @classmethod
    def should_load(cls, spec: Mapping[str, Any], settings: Mapping[str, Any], *, session: SessionContext) -> bool:
        """Off unless the agent names a receive API plugin that queues messages for the model to see."""
        del settings, session
        return _receive_type(spec) in _QUEUEING

    def make_instance(self, session: SessionContext | None) -> InboxTools:
        spec = dict(session.spec) if session is not None else {}
        return InboxTools(
            tool_reads=_receive_type(spec) == "tool",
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
