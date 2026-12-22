#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""M_spec — the Mealy δ that decides whether a ``spec_delta`` applies. It is the only place that decides.

The running spec belongs to the session. Whoever proposes a change (an operator, the model, a layer) proposes
it against a state it has seen; this machine looks at the session's lifecycle state and at the state the
change was computed from, and outputs a verdict. Nothing else orders spec writes: no lock, and no plugin
carries its own guard. A plugin only re-reads and proposes again after a ``CONFLICT``.

* ``APPLY``: the session is live and, when the change names the state it expects, that is still the state.
* ``BUSY``: the session is being checkpointed or is over; a snapshot never sees a half-revised spec.
* ``REJECT``: the change cannot take effect (the shared check, ``mas.ctl.session.live_change``, found a problem in the
  spec as it would become). It never becomes a revision.
* ``CONFLICT``: someone changed the state since the proposer read it.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any

from mas.runtime.session.rules import delta_verdict
from mas.runtime.session.state import SessionStatus


class SpecConflict(ValueError):
    """A delta was computed from a state the running spec no longer has. Re-read and propose it again."""


class SpecRejected(ValueError):
    """The shared check found a problem in the spec a delta would produce. ``findings`` lists them."""

    def __init__(self, findings: list[str]) -> None:
        super().__init__("; ".join(findings))
        self.findings = list(findings)


class SpecVerdict(str, Enum):
    APPLY = "apply"
    BUSY = "busy"
    REJECT = "reject"
    CONFLICT = "conflict"


_CLOSED = frozenset({SessionStatus.CHECKPOINTING, SessionStatus.TERMINATED})


def spec_on_delta(
    lifecycle: SessionStatus,
    current: Mapping[str, Any] | str | None,
    expected: Mapping[str, Any] | str | None = None,
    *,
    guarded: bool = False,
    invalid: bool = False,
) -> SpecVerdict:
    """The verdict on one delta, from the table ``spec_delta``. *guarded* deltas apply only to the state they
    expected (``None`` is ``{}``). *invalid* is the result of the shared check on the spec the delta would produce."""
    stale = guarded and (current or {}) != (expected or {})
    return SpecVerdict(delta_verdict(closed=lifecycle in _CLOSED, invalid=invalid, stale=stale))
