#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Receive API plugins: what an agent does with what it receives."""

from mas.library.standard.plugins.receive_api.forward import Forward
from mas.library.standard.plugins.receive_api.hybrid import Hybrid
from mas.library.standard.plugins.receive_api.inbox import Inbox
from mas.library.standard.plugins.receive_api.on_delegation import OnDelegation
from mas.library.standard.plugins.receive_api.tool import Tool

__all__ = ["Forward", "Hybrid", "Inbox", "OnDelegation", "Tool"]
