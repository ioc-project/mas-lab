#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Current lab invoke: one MAS run, one attempt."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping

from mas.lab.benchmark.execution.completeness import invoke_is_complete
from mas.lab.benchmark.execution.retry import failure_class_of, runner_outcome
from mas.lab.benchmark.execution.roles import AttemptResult, NoParams
from mas.runtime.reliability.classify import is_gateway_refused_text

REFUSED_NOTE = (
    " [run left in error: the endpoint's gateway refused a call, so the load was over what it accepts; "
    "lower schedule.parallel_scenarios, or use `admission: {plugin: gauss}`, then retry with `mas-lab benchmark runs`]"
)

RUNNER_GRACE_S = 5.0
"""How long past its deadline the runner may take to unwind and report its own error."""


def _reason(exc: BaseException) -> str:
    """The exception's message, or its type name when it has none (``RuntimeError()``, a bare ``assert``)."""
    return str(exc) if str(exc).strip() else type(exc).__name__


class NativeExecutor(NoParams):
    plugin_id = "native"
    timeout_s: float | None = None
    """Per-attempt bound, seconds; ``None`` is no limit. The host sets this from ``executor.timeout``."""

    def is_complete(self, result_dict: dict, *, status: str, error: str = "") -> bool:
        return invoke_is_complete(status=status, error=error)

    async def attempt(
        self,
        do_run: Callable[[float | None], dict],
        *,
        before_attempt: Callable[[], Awaitable[None]] | None = None,
    ) -> AttemptResult:
        if before_attempt is not None:
            try:
                await before_attempt()
            except Exception as exc:
                # The MAS never starts on unprepared state, and a retry would not repair it.
                return AttemptResult({}, "error", _reason(exc), "", fatal=True)
        limit = None if self.timeout_s is None else float(self.timeout_s)
        # the one deadline (None: no limit): the runner stops its turns at it
        deadline = None if limit is None else time.monotonic() + limit
        try:
            # The runner ends itself at the deadline and says why; only a thread stuck past the grace is abandoned.
            result = await asyncio.wait_for(
                asyncio.to_thread(do_run, deadline), timeout=None if limit is None else limit + RUNNER_GRACE_S
            )
        except TimeoutError:
            return AttemptResult(
                {},
                "error",
                f"run timed out after {limit:g}s (executor.timeout)",
            )
        except Exception as exc:
            return AttemptResult({}, "error", _reason(exc), failure_class=failure_class_of(exc))
        if not isinstance(result, Mapping):
            return AttemptResult(
                {},
                "error",
                f"the runner returned {type(result).__name__}, not a result mapping",
            )
        status, error, output = runner_outcome(result)
        # The output is text: a runner that answers content None (or a number) still gives text.
        output = output if isinstance(output, str) else "" if output is None else str(output)
        error = error if isinstance(error, str) else str(error)
        if status == "error" and is_gateway_refused_text(error):
            # Final here: a retry would run at the same load and its wait would stretch the run's time.
            # The run ends in error with the reason; `mas-lab benchmark runs retry` runs it in a later round.
            return AttemptResult(result, status, error + REFUSED_NOTE, output, fatal=True)
        return AttemptResult(result, status, error, output, failure_class=failure_class_of(dict(result)))
