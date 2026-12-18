#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""lifecycle_hook plugins: what mas-ctl calls when an exposure or a run opens or closes. ``log`` writes one line."""

from mas.library.standard.plugins.hooks.log_hook import LogHook

__all__ = ["LogHook"]
