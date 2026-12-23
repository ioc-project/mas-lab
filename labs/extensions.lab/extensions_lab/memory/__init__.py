#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Letta core memory as a memory backend (``letta:`` addresses) — local to this lab.

A thin adapter around upstream Letta Block/Memory classes that implements the MAS ``memory`` contract. It is
intentionally minimal and self-contained.
"""

from .letta_wrapper import LettaCoreMemory

__all__ = ["LettaCoreMemory"]
