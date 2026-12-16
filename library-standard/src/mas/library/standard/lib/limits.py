#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parsing of the numeric limits that governance plugins take from a spec."""

from __future__ import annotations


def number_limit(owner: str, name: str, raw: object, *, allow_zero: bool) -> float | None:
    """``None`` for unset, else *raw* as a float: a number (never a bool or NaN) that is ``> 0``, or ``>= 0`` with
    *allow_zero*. Anything else raises ``ValueError`` that names ``owner.name``."""
    if raw is None:
        return None
    ok = (
        isinstance(raw, (int, float))
        and not isinstance(raw, bool)
        and raw == raw
        and (raw >= 0 if allow_zero else raw > 0)
    )
    if not ok:
        raise ValueError(f"{owner}.{name} must be a number {'>=' if allow_zero else '>'} 0, got {raw!r}")
    return float(raw)  # type: ignore[arg-type]
