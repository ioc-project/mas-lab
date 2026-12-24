#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""`tools list --output` writes the interface document of a server to a file."""

from __future__ import annotations

import json

from library_ioa.plugins.mcp import client as client_module
from library_ioa.plugins.mcp.server import main


def test_tools_list_writes_the_interface_document(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, url):
            self.url = url

        async def list_tools(self):
            return [{"name": "echo", "description": "d", "inputSchema": {"type": "object"}}]

    monkeypatch.setattr(client_module, "MCPClient", FakeClient)
    out = tmp_path / "MCP-interface.json"
    assert main(["tools", "list", "--url", "http://x/mcp", "--output", str(out)]) == 0
    assert json.loads(out.read_text())["tools"][0]["name"] == "echo"
