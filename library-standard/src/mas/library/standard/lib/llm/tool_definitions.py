#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The OpenAI ``tools`` array an engine offers: the delegation plugin's tools and the tool provider's."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mas.runtime.registry.tool_servers import ManifestToolProvider
else:
    ManifestToolProvider = Any


def _manifest_agent_id(manifest: dict | None, agent_id: str | None) -> str | None:
    if agent_id:
        return agent_id
    name = ((manifest or {}).get("metadata") or {}).get("name")
    return str(name) if name else None


def openai_tools(
    manifest: dict | None,
    *,
    base_dir: Path | None = None,
    agent_id: str | None = None,
    tool_provider: ManifestToolProvider | None = None,
    peer_descriptions: dict[str, str] | None = None,
    delegation: Any = None,
    ctx: Any = None,
) -> list[dict[str, Any]]:
    """Build OpenAI ``tools`` from loaded manifest tools and the tools of the delegation plugin's apis.

    ``ctx`` is forwarded to ``tool_provider.list_openai_tools()`` so tools
    whose valid-argument set is only known at runtime can build an accurate
    schema (see ManifestToolProvider.list_tools's docstring).
    """
    aid = _manifest_agent_id(manifest, agent_id)
    out: list[dict[str, Any]] = (
        list(delegation.collect_openai_tools(manifest, agent_id=aid, peer_descriptions=peer_descriptions))
        if delegation is not None
        else []
    )
    seen = {t["function"]["name"] for t in out if t.get("function")}
    if tool_provider is not None:
        for tool in tool_provider.list_openai_tools(ctx=ctx):
            name = tool.get("function", {}).get("name")
            if name and name not in seen:
                out.append(tool)
                seen.add(name)
    return out
