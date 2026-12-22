"""Tiny stdio MCP server for trace tests, built with the lab's tool wrapper: ``whose_trace`` answers with the trace
the call arrived in (the ``traceparent`` ambient in the tool, and the trace id and cause span the host would record)."""

import json

from library_ioa.plugins.mcp.server import _wrapped_tool_fn
from mas.library.standard.lib.comm.headers import get_headers
from mas.runtime.boundary.agentcomm.protocol import current_span, current_trace
from mcp.server.mcpserver import MCPServer


class _Tool:
    async def call_tool(self, tool_name: str, arguments: dict) -> str:
        return json.dumps(
            {"traceparent": get_headers().get("traceparent", ""), "trace": current_trace(), "span": current_span()}
        )


server = MCPServer("trace-server")
server.add_tool(_wrapped_tool_fn("whose_trace", "the trace of the call", [], _Tool()), name="whose_trace")

if __name__ == "__main__":
    server.run()
