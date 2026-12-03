#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Delegation plugin contract — ``delegate_to_*`` tool execution over CommBus."""

from __future__ import annotations

from typing import Any, Protocol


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
