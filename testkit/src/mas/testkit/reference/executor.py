#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An executor that declares a ``timeout_s``, so the timeout invariant runs on a plugin."""

from __future__ import annotations

import asyncio
import time

from mas.lab.benchmark.execution.retry import hidden_peer_failure
from mas.lab.benchmark.execution.roles import AttemptResult, NoParams

RUNNER_GRACE_S = 5.0


class Executor(NoParams):
    """Runs a body once in a thread, with a ``timeout_s`` the host sets."""

    plugin_id = "reference"
    timeout_s = 300.0

    def is_complete(self, result_dict, *, status, error=""):
        return status != "error"

    async def attempt(self, do_run, *, before_attempt=None):
        if before_attempt is not None:
            try:
                await before_attempt()
            except Exception as exc:
                return AttemptResult({}, "error", str(exc) or type(exc).__name__, "", fatal=True)
        limit = float(getattr(self, "timeout_s", 300.0))
        deadline = time.monotonic() + limit
        try:
            result = await asyncio.wait_for(asyncio.to_thread(do_run, deadline), timeout=limit + RUNNER_GRACE_S)
        except TimeoutError:
            return AttemptResult({}, "error", f"run timed out after {limit:g}s")
        except Exception as exc:
            return AttemptResult({}, "error", str(exc) or type(exc).__name__)
        return self.outcome(result)

    def outcome(self, result):
        if not isinstance(result, dict):
            return AttemptResult({}, "error", f"the runner returned {type(result).__name__}, not a result")
        output = str(result.get("content") or "")
        if result.get("status") == "error":
            return AttemptResult(result, "error", output or "execution error", output)
        if hidden_peer_failure(output):
            return AttemptResult(result, "error", output, output)
        return AttemptResult(result, "ok", "", output)
