#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Header checks the HTTP transport and its protocol plugins share (a protocol does not import the transport)."""

from __future__ import annotations

from collections.abc import Mapping

from mas.library.standard.lib.comm.headers import validate_headers
from mas.runtime.boundary.agentcomm.protocol import AgentCommError

# Headers the HTTP client writes from the request itself; a row or a send that set them could split or
# re-route the request.
_FRAMING_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "keep-alive", "upgrade", "te", "trailer"}
)


def sendable(headers: Mapping[str, str] | None) -> dict[str, str]:
    """``headers`` validated, names lowercased; ``AgentCommError`` for a framing header."""
    checked = validate_headers(headers)
    framing = sorted(set(checked) & _FRAMING_HEADERS)
    if framing:
        raise AgentCommError(f"http transport sets {', '.join(framing)} itself")
    return checked
