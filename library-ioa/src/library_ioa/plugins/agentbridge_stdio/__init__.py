#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An agent served over the subprocess protocol of the AGNTCY agentbridge (``generic-stdio``)."""

from library_ioa.plugins.agentbridge_stdio.exposure import AgentbridgeStdioApp, AgentbridgeStdioExposure

__all__ = ["AgentbridgeStdioApp", "AgentbridgeStdioExposure"]
