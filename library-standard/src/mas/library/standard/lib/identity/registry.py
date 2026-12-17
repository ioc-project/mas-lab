#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Find an identity scheme class by name. Hosts and plugins ask here, so none imports the identity layer for it."""

from __future__ import annotations

from collections.abc import Mapping

SCHEME_TYPE = "identity_scheme"


def lookup_scheme(name: str, extra: Mapping[str, type] | None = None) -> type | None:
    """The scheme class named ``name``: ``extra`` first, then the ``identity_scheme`` plugin registry."""
    if extra is not None and name in extra:
        return extra[name]
    from mas.runtime.registry import PluginUnavailable, get_registry

    info = get_registry().resolve_by_type(SCHEME_TYPE, name)
    if info is None:
        return None
    try:
        return info.load_class()
    except (PluginUnavailable, ImportError):
        return None
