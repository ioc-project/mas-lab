#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The decisions of a session, read off its tables: its lifecycle, the verdict on a spec change, and where a steer goes.

``session_status``, ``spec_delta`` and ``steer_route`` are specs of the runtime (``mas/runtime/machines/specs``). The
session and the control calls hold the facts and apply what a table outputs. Entering and leaving ``checkpointing``
and ``terminated`` is the table of the checkpoint and restore, not this one (the ``checkpoint`` table of the kernel,
``mas.runtime.kernel.control.checkpoint_status``, for the status around a snapshot).
"""

from __future__ import annotations

from mas.runtime.machines import spec as _machines

_STATUS = _machines.load("session_status")
_DELTA = _machines.load("spec_delta")
_STEER = _machines.load("steer_route")


def status_step(status: str, event: str) -> tuple[str, str]:
    """One step of the lifecycle: the status afterwards and the output (``pause``, ``resume``, ``stopped``...)."""
    (after,), out = _machines.step(_STATUS, (str(getattr(status, "value", status)),), event)
    return after, out


def delta_verdict(*, closed: bool, invalid: bool, stale: bool) -> str:
    """``apply``, ``busy``, ``reject`` or ``conflict`` for one change to the running spec."""
    state = tuple("yes" if flag else "no" for flag in (closed, invalid, stale))
    return _machines.step(_DELTA, state, "delta")[1]


def steer_route(mode: str, *, paused: bool, peer: bool, llm: bool, turn: bool) -> str:
    """Where a steer of ``mode`` (``after``, ``preempt``, ``replace``) goes, given what is in flight."""
    state = tuple("yes" if flag else "no" for flag in (paused, peer, llm, turn))
    return _machines.step(_STEER, state, mode)[1]
