#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An MCP tool provider that claims its tools by name, so the invariants of a claim run on a plugin."""

from __future__ import annotations

from library_ioa.plugins.mcp.provider import MCPToolProvider


class ClaimedMcp(MCPToolProvider):
    """The MCP provider with a ``tools_claim`` that is a tuple of names (the kit builds it over its stub client)."""
