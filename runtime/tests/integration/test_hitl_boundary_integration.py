#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The payload of a HITL request."""

from mas.runtime.kernel.hitl_request import tool_hitl_context
from mas.runtime.kernel.state import QProduct


def test_tool_hitl_context_includes_pending_tool():
    q = QProduct()
    q.assign("pending_tool_name", "web_search")
    q.assign("pending_tool_args", {"q": "paris"})
    ctx = tool_hitl_context(q, user_text="find hotels")
    assert ctx["tool_name"] == "web_search"
    assert ctx["user_message"] == "find hotels"
