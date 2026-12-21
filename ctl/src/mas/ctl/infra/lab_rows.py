#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``Datastore`` rows of the infra the current job is bound to."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.workspace.config import bound_infra_refs


def _bound() -> Any | None:
    """The resolved infra of the bound refs, or ``None`` when no job bound any."""
    refs = bound_infra_refs()
    if not refs:
        return None
    # Absolute refs need no anchor; relative ones resolve from the workspace root.
    absolute = all(Path(ref).is_absolute() for ref in refs)
    return resolve_infra_refs(refs, anchor=Path(refs[0]).parent if absolute else None)


def bound_store(name: str) -> dict[str, Any] | None:
    """The merged ``stores[name]`` row, or ``None`` when no infra is bound or the row is absent."""
    resolved = _bound()
    row = None if resolved is None else resolved.stores.get(name)
    return None if row is None else dict(row)
