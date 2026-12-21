#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The facts the kernel remembers between steps: what was offered, what is blacklisted, what a human already approved.

One value (:class:`Facts`) and one table of operations. Each field has a scope: ``turn`` (put back when a user input
starts a turn), ``session`` (kept across turns) or ``flow`` (put back when a turn ends).
"""

from __future__ import annotations

from typing import Any, NamedTuple

from mas.runtime.kernel.store import Op, Store, frozen

__all__ = ["FACTS", "SCOPES", "Facts"]


class Facts(NamedTuple):
    """The facts of the run. A value: an operation returns a new one."""

    # Last LLM call's OpenAI ``tools`` names: None until an LLM return records them; kept across tool results so egress
    # governance can compare the pending tool to what the model saw.
    offered_tools: tuple[str, ...] | None = None
    # Tools skipped for the rest of the session by a BLACKLIST verdict, by name: other tools are unaffected.
    tool_blacklist: tuple[str, ...] = ()
    cot_pass: int = 0
    gov_retry_count: int = 0
    hitl_skip_committed: bool = False
    hitl_block_committed: bool = False
    hitl_tools_approved_turn: bool = False
    hitl_results_approved_turn: bool = False
    # A human approval covers the call it was asked for; the id a call is judged under when it is judged again (after
    # a human answer or a retry): 0 = a new call.
    hitl_gov_override: bool = False
    call_cid: int = 0

    def __copy__(self) -> Facts:
        return self

    def __deepcopy__(self, memo: dict) -> Facts:
        return self


SCOPES = {
    "offered_tools": "session",
    "tool_blacklist": "session",
    "cot_pass": "turn",
    "gov_retry_count": "turn",
    "hitl_skip_committed": "turn",
    "hitl_block_committed": "turn",
    "hitl_tools_approved_turn": "turn",
    "hitl_results_approved_turn": "turn",
    "hitl_gov_override": "flow",
    "call_cid": "flow",
}
FIELDS = {name: name for name in SCOPES}
_DEFAULT = Facts()
assert set(SCOPES) == set(Facts._fields)


def _reset(facts: Facts, scope: str) -> Facts:
    names = {
        n: getattr(_DEFAULT, n) for n, s in SCOPES.items() if s == scope and getattr(facts, n) != getattr(_DEFAULT, n)
    }
    return facts._replace(**names) if names else facts


def _set(facts: Facts, field: str, value: Any) -> tuple[Facts, None]:
    if field not in SCOPES:
        raise KeyError(f"facts has no field {field!r}")
    return facts._replace(**{field: frozen(value)}), None


def _take(facts: Facts, field: str) -> tuple[Facts, Any]:
    """Read a fact and put it back to its default: a call takes what was kept for it, so it cannot leak to the next."""
    return facts._replace(**{field: getattr(_DEFAULT, field)}), getattr(facts, field)


def listed(blacklist: tuple[str, ...], scheduled: str, tool: str) -> bool:
    """The fact ``listed`` of ``kernel.yaml``: a tool call whose tool is on the blacklist (that tool, no other call)."""
    return scheduled == "TOOL_CALL" and tool in blacklist


def _blacklist(facts: Facts, tool: str) -> tuple[Facts, bool]:
    """A tool is skipped for the rest of the session (False when it already was)."""
    if tool in facts.tool_blacklist:
        return facts, False
    return facts._replace(tool_blacklist=(*facts.tool_blacklist, tool)), True


def _retried(facts: Facts) -> tuple[Facts, int]:
    """Governance asked again for a call: the answer is the number of retries so far this turn."""
    return facts._replace(gov_retry_count=facts.gov_retry_count + 1), facts.gov_retry_count + 1


def _turn_started(facts: Facts) -> tuple[Facts, None]:
    return _reset(facts, "turn"), None


def _turn_ended(facts: Facts) -> tuple[Facts, None]:
    return _reset(facts, "flow"), None


_W = frozenset
_TURN = _W(n for n, s in SCOPES.items() if s == "turn")
_FLOW = _W(n for n, s in SCOPES.items() if s == "flow")
FACTS = Store(
    "facts",
    Facts,
    {
        "set": Op(_set, _W(Facts._fields), "assign one fact"),
        "take": Op(_take, _W(Facts._fields), "read a fact and put it back to its default"),
        "blacklist": Op(_blacklist, _W({"tool_blacklist"}), "a tool is skipped for the session"),
        "retried": Op(_retried, _W({"gov_retry_count"}), "governance asked again"),
        "turn_started": Op(_turn_started, _TURN, "a user input starts a turn"),
        "turn_ended": Op(_turn_ended, _FLOW, "a turn ended"),
    },
)
step = FACTS.step
