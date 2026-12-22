#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""IncrementalStep protocol and helpers for run-scope A-class folds."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from mas.lab.benchmark.pipeline.keys import RunKey
from mas.lab.benchmark.pipeline.models import StepOutput


@runtime_checkable
class IncrementalStep(Protocol):
    VERSION: str
    resource: str

    def begin(self, key: RunKey, ctx: Any) -> None: ...

    def on_batch(self, batch: list[dict[str, Any]], ctx: Any) -> None: ...

    def snapshot(self) -> bytes: ...

    def restore(self, blob: bytes) -> None: ...

    async def finish(self, ctx: Any) -> StepOutput: ...


def declared_callable(step: object, name: str):
    """Return *name* if the step's class (not PipelineStep) defines it."""
    for cls in type(step).mro():
        if cls is object:
            break
        found = cls.__dict__.get(name)
        if callable(found):
            from mas.lab.benchmark.pipeline.core import PipelineStep

            if cls is PipelineStep:
                return None
            return found
    return None


def folds_batches(step: object) -> bool:
    """True when the step class implements ``on_batch`` (live or sealed fold).

    YAML ``mode: batch`` or ``realtime: false`` does not fold: the step
    draws once from its inputs when the pipeline seals. ``mode: live``
    and ``mode: mixed`` fold when the class implements ``on_batch``.
    """
    from mas.lab.benchmark.pipeline.core import PipelineStep

    mode = str(getattr(step, "mode", "") or "").strip().lower()
    if mode == "batch":
        return False
    if isinstance(step, PipelineStep) and step.realtime is False and mode not in {"live", "mixed"}:
        return False
    return declared_callable(step, "on_batch") is not None


def step_version(step: object) -> str:
    version = type(step).__dict__.get("VERSION")
    if version:
        return str(version)
    try:
        import hashlib
        import inspect

        src = inspect.getsource(type(step))
        return hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]
    except Exception:
        return "0"


def default_on_batch(step: Any, batch: list[dict[str, Any]], ctx: Any) -> None:
    on_batch = declared_callable(step, "on_batch")
    if on_batch is not None:
        on_batch(step, batch, ctx)
        return
    step.on_batch(batch, ctx)


class ProgressiveStep(Protocol):
    def partial(self, ctx: Any, children: list[Any]) -> list[dict]: ...
