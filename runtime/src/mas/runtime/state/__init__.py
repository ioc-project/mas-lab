#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kernel-owned typed state maps, serialized with the checkpoint."""

from mas.runtime.state.accounting import ACCOUNTING_MAP, Accounting, ensure_accounting, record_admitted
from mas.runtime.state.codec import StateCodecError, UnsupportedStateTypeError
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.runtime.state.kernel_maps import (
    KERNEL_MAPS,
    ROSTER_MAP,
    USAGE_MAP,
    Roster,
    Usage,
    ensure_kernel_maps,
    fill_roster,
)
from mas.runtime.state.permits import PERMITS_MAP, Permits, ensure_permits, store_of
from mas.runtime.state.registry import (
    KERNEL_KIND,
    STATEFUL_KINDS,
    DeclaresTools,
    StateRegistry,
    StateView,
    bind_stateful,
    plugin_map_name,
)

__all__ = [
    "ACCOUNTING_MAP",
    "KERNEL_MAPS",
    "ROSTER_MAP",
    "USAGE_MAP",
    "Roster",
    "Usage",
    "ensure_kernel_maps",
    "fill_roster",
    "PERMITS_MAP",
    "KERNEL_KIND",
    "STATEFUL_KINDS",
    "DeclaresTools",
    "Accounting",
    "Permits",
    "PluginState",
    "StateCodecError",
    "StateRegistry",
    "StateView",
    "Stateful",
    "UnsupportedStateTypeError",
    "bind_stateful",
    "ensure_accounting",
    "ensure_permits",
    "plugin_map_name",
    "store_of",
    "record_admitted",
    "state_field",
]
