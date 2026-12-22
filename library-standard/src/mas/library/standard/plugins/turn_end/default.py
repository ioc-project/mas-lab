#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``turn_end`` ``default``: the call a turn with no termination makes, as written in the spec.

``end`` (a regular end) and ``error`` (a failure, or a request past its bound) are each ``{call, with}``: a tool
of the agent's send APIs and its arguments, for example ``{call: send, with: {to: reviewer, end: true}}`` or
``{call: reply}``. Left out, nothing is sent (an error is then raised). ``max_turns`` and ``max_s`` bound a request at
the agent: past the bound no turn runs, and that is a failure of the agent. ``max_delegations`` is how many answers a
turn may wait for at once (its fan-out; ``0``: it delegates nothing), ``max_depth`` how many delegations may lead to
one of its turns; past either, the delegation is refused with its ``[send]`` error. Left out, none is bounded.
Pure: no I/O, no clock.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from mas.library.standard.lib.comm.turn_end import check_call
from mas.runtime.contracts.send_api import AddressView
from mas.runtime.contracts.turn_end import ERROR, EndCall, Stop, TurnContext, TurnEndError

ROUND_LIMIT = "round_limit"
DEADLINE = "deadline"


def _call(key: str, raw: Any) -> EndCall | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) - {"call", "with"} or not str(raw.get("call") or "").strip():
        raise TurnEndError(f"turn_end {key} is {{call: <tool>, with: {{...}}}}, got {raw!r}")
    args = raw.get("with") or {}
    if not isinstance(args, Mapping):
        raise TurnEndError(f"turn_end {key}.with is a mapping of the call's arguments")
    return EndCall(str(raw["call"]).strip(), dict(args))


class DefaultCall:
    """The configured call for a regular end and for an error, and the bound."""

    plugin_id = "turn_end"
    #: The settings the plugin takes; the kit holds it to the invariants of the ones it names.
    SETTINGS = frozenset({"end", "error", "max_turns", "max_s", "max_delegations", "max_depth"})

    def __init__(
        self,
        *,
        end: Mapping[str, Any] | None = None,
        error: Mapping[str, Any] | None = None,
        max_turns: int | None = None,
        max_s: float | None = None,
        max_delegations: int | None = None,
        max_depth: int | None = None,
    ) -> None:
        if max_turns is not None and (isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1):
            raise TurnEndError("turn_end max_turns must be an integer of at least 1")
        if max_s is not None and (
            isinstance(max_s, bool) or not isinstance(max_s, (int, float)) or not math.isfinite(max_s) or max_s <= 0
        ):
            raise TurnEndError("turn_end max_s must be a positive number, not nan or infinity")
        for name, value, least in (("max_delegations", max_delegations, 0), ("max_depth", max_depth, 1)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < least):
                raise TurnEndError(f"turn_end {name} must be an integer of at least {least}")
        self.max_delegations, self.max_depth = max_delegations, max_depth
        self.calls = {"end": _call("end", end), "error": _call("error", error)}
        self.max_turns, self.max_s = max_turns, max_s

    def end(self, ctx: TurnContext) -> EndCall | None:
        return self.calls["error" if ctx.outcome == ERROR else "end"]

    def stop(self, done: int, elapsed_s: float) -> Stop | None:
        if self.max_turns is not None and done >= self.max_turns:
            return Stop(ROUND_LIMIT)
        if self.max_s is not None and elapsed_s >= self.max_s:
            return Stop(DEADLINE)
        return None

    def check(self, agent: str, reach: Mapping[str, AddressView], spec: Mapping[str, Any] | None) -> None:
        bounded = bool(self.max_turns or self.max_s)
        for key, call in self.calls.items():
            if call is not None:
                check_call(key, call, agent, reach, spec, bounded)
