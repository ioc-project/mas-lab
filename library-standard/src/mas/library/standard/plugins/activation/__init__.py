#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Activation plugins: what wakes an agent's design pattern."""

from mas.library.standard.plugins.activation.hybrid import Hybrid
from mas.library.standard.plugins.activation.inbox import Inbox
from mas.library.standard.plugins.activation.on_delegation import OnDelegation
from mas.library.standard.plugins.activation.tool import Tool

__all__ = ["Hybrid", "Inbox", "OnDelegation", "Tool"]
