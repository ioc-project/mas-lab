#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Keep third-party real-time observability off unless the user opts in.

The ``ioa-observe-sdk`` dependency (see the telemetry library) defaults ``OBSERVE_REALTIME_OBSERVABILITY_ENABLED`` to
``"true"`` when unset upstream. MAS Lab pins it off by default: real-time span emission is opt-in, not implied by
installing the SDK. An explicit value in the process environment is left alone (``setdefault``).

A plugin that has a flag of its own pins it in its own package.

Why this module writes ``os.environ``: the SDK reads its flag only from the process environment, with no API to pass
it. This is the one runtime exception to "no environment access": it writes one fixed, non-secret constant
(``"false"``) with ``setdefault``, and never reads a host value into MAS Lab. The host-read guard tests allowlist
this file for that write.
"""

from __future__ import annotations

import os

OBSERVE_REALTIME_FLAG = "OBSERVE_REALTIME_OBSERVABILITY_ENABLED"


def pin_third_party_otel_off() -> None:
    """Default-disable third-party real-time observability the user did not opt into."""
    os.environ.setdefault(OBSERVE_REALTIME_FLAG, "false")


pin_third_party_otel_off()
