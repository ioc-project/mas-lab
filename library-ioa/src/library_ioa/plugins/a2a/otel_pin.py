#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep the A2A SDK's own OpenTelemetry instrumentation off unless the user opts in.

MAS Lab emits OTel only through the ``otel`` observability plugin. Recent a2a-sdk releases turn tracing on whenever
``opentelemetry`` is importable (default ``OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=true``), wrapping async work in
``start_as_current_span``. Those spans attach/detach contextvars tokens. When the work finishes on another thread or
asyncio task (the A2A client's thread-pool ``asyncio.run`` bridge does exactly that) OpenTelemetry logs
``ValueError: Token was created in a different Context`` at ERROR, one full traceback per call (GitHub issue #127).

The flag is read once at import of ``a2a.utils.telemetry``, so this module must run before any ``a2a`` import: the
package ``library_ioa`` imports it first. The CLI overwrites the flag from ``transport.<protocol>.sdk_spans`` after it
parses the manifest, still before the SDK is imported. An explicit ``=true`` in the process environment is left alone
(``setdefault``). This does **not** set ``OTEL_SDK_DISABLED``: that would disable the first-party ``otel`` plugin.

The SDK reads its flag only from the process environment, so the pin writes one fixed, non-secret constant (``"false"``)
and never reads a host value into MAS Lab. The flag is declared to the runtime (``declare_process_keep``) so the
scrubbed environment and the lab children keep it.
"""

from __future__ import annotations

import os

from mas.runtime.envkeys import declare_process_keep

A2A_SDK_OTEL_FLAG = "OTEL_INSTRUMENTATION_A2A_SDK_ENABLED"


def pin_a2a_sdk_otel_off() -> None:
    """Default-disable the SDK's OTel auto-instrumentation when the user did not opt in."""
    os.environ.setdefault(A2A_SDK_OTEL_FLAG, "false")


declare_process_keep([A2A_SDK_OTEL_FLAG])
pin_a2a_sdk_otel_off()
