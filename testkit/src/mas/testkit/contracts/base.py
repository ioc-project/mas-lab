#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What every contract of the kit shares: invariants registered under ids that never change, run one by one.

An id is never reused and never renumbered, so a certificate that names it keeps its meaning.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any

Invariants = dict[str, tuple[str, Callable[[Any], None]]]
Report = list[tuple[str, str, str, str]]


class NotChecked(Exception):
    """An invariant the subject gave no hook for: reported as skipped, never as held."""


def make_registry() -> tuple[Invariants, Callable[[str, str], Callable]]:
    """A contract's invariants and the decorator that registers one under its id."""
    invariants: Invariants = {}

    def invariant(inv_id: str, statement: str):
        def register(fn: Callable[[Any], None]) -> Callable[[Any], None]:
            assert inv_id not in invariants, f"{inv_id} is used twice"
            invariants[inv_id] = (statement, fn)
            return fn

        return register

    return invariants, invariant


#: The failing trace of each invariant that failed or errored in the last :func:`run_all`, by id: the frames of the
#: check and the message that stopped it. A report shows it on request (``--trace``).
TRACES: dict[str, str] = {}


def _trace(exc: BaseException) -> str:
    frames = traceback.format_exception(type(exc), exc, exc.__traceback__)
    return "".join(frames).rstrip()


def run_all(invariants: Invariants, subject: Any, only: list[str] | None = None) -> Report:
    """Run each invariant on its own: ``(id, statement, verdict, detail)``, verdict ok, skip, fail or error."""
    TRACES.clear()
    report: Report = []
    for inv_id, (statement, fn) in invariants.items():
        if only and inv_id not in only:
            continue
        try:
            fn(subject)
            report.append((inv_id, statement, "ok", ""))
        except NotChecked as exc:
            report.append((inv_id, statement, "skip", str(exc)))
        except AssertionError as exc:
            TRACES[inv_id] = _trace(exc)
            report.append((inv_id, statement, "fail", str(exc)))
        except Exception as exc:  # noqa: BLE001  (a check that cannot run is reported, not hidden)
            TRACES[inv_id] = _trace(exc)
            report.append((inv_id, statement, "error", f"{type(exc).__name__}: {exc}"))
    return report
