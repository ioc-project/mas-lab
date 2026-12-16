#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Records as plain data a file can hold: the one helper the JSONL and OpenTelemetry sinks share."""

from __future__ import annotations

CIRCULAR = "<circular>"


def _is_plain(value: object, path: frozenset[int]) -> bool:
    if isinstance(value, dict):
        if id(value) in path:
            return False
        path = path | {id(value)}
        return all(type(k) is str and _is_plain(v, path) for k, v in value.items())
    if isinstance(value, list):
        if id(value) in path:
            return False
        path = path | {id(value)}
        return all(_is_plain(v, path) for v in value)
    return not isinstance(value, (tuple, set, frozenset))


def _rebuild(value: object, path: frozenset[int]) -> object:
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        if id(value) in path:
            return CIRCULAR
        path = path | {id(value)}
        if isinstance(value, dict):
            return {str(k): _rebuild(v, path) for k, v in value.items()}
        return [_rebuild(v, path) for v in value]
    return value


def plain_data(value: object) -> object:
    """``value`` as plain data: string keys, lists for tuples and sets, a back reference (a cycle) replaced by the
    marker ``"<circular>"``. A value that is already plain is returned as it is, without a copy."""
    return value if _is_plain(value, frozenset()) else _rebuild(value, frozenset())
