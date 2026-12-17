#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Model calls made by pipeline steps (a judge, a prompt proposer), counted apart from the agents' own.

A step that calls a model puts ``model_calls`` (calls by model) in its output metadata. The step runners record
it here, a batch starts with an empty ledger, and the batch summary prints it, so a run says what its
measuring tools spent next to what the agents spent.
"""

from __future__ import annotations

import threading
from typing import Any

_LOCK = threading.Lock()
_CALLS: dict[str, dict[str, int]] = {}


def reset() -> None:
    """Start a batch with an empty ledger."""
    with _LOCK:
        _CALLS.clear()


def record(step: str, metadata: dict[str, Any] | None) -> None:
    """Add the ``model_calls`` of a step's output metadata to the ledger under the step's name."""
    calls = (metadata or {}).get("model_calls")
    if not isinstance(calls, dict) or not calls:
        return
    with _LOCK:
        mine = _CALLS.setdefault(step, {})
        for model, n in calls.items():
            mine[str(model)] = mine.get(str(model), 0) + int(n)


def snapshot() -> dict[str, dict[str, int]]:
    """Calls by step, then by model."""
    with _LOCK:
        return {step: dict(models) for step, models in _CALLS.items()}


def summary_lines() -> list[str]:
    """One line per step, ``<step>: <model> <n>, ...``, with a total; empty when no step called a model."""
    ledger = snapshot()
    if not ledger:
        return []
    lines = [
        f"{step}: " + ", ".join(f"{m} {n}" for m, n in sorted(models.items()))
        for step, models in sorted(ledger.items())
    ]
    total = sum(n for models in ledger.values() for n in models.values())
    return [*lines, f"total {total} (apart from the agents' own calls)"]
