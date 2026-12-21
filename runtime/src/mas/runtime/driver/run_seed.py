#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The run's seed: one number for every model call of a run, set by whoever starts the run (mas-ctl or the lab)."""

from __future__ import annotations

from contextvars import ContextVar, Token

_current: ContextVar[int | None] = ContextVar("mas_run_seed", default=None)


def bind_run_seed(seed: int | None) -> Token:
    """Make ``seed`` the run's seed for the engines built from here on; ``None`` leaves each model's own."""
    return _current.set(seed)


def reset_run_seed(token: Token) -> None:
    _current.reset(token)


def current_run_seed() -> int | None:
    return _current.get()
