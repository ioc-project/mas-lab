#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Kernel product state — Q (control tuple) and run ledger (shared turn data)."""

from __future__ import annotations

import copy
from dataclasses import MISSING, dataclass, field, fields
from operator import attrgetter
from typing import Any

from mas.runtime.kernel import calls as calls_store
from mas.runtime.kernel import facts as facts_store
from mas.runtime.kernel import holds as holds_store
from mas.runtime.kernel.calls import Calls
from mas.runtime.kernel.facts import Facts
from mas.runtime.kernel.holds import Holds
from mas.runtime.kernel.ledger import Ledger, ResultOutcome, RunEvent, latest
from mas.runtime.kernel.ledger import step as ledger_step
from mas.runtime.kernel.peers import Peers
from mas.runtime.kernel.peers import step as peers_step
from mas.runtime.kernel.store import FrozenDict
from mas.runtime.kernel.types import (
    CtxState,
    DpState,
    GovState,
    HitlHold,
    InflightKind,
    LifecycleState,
    MemoryState,
    ModelState,
    OutboundWait,
    ScheduledEgress,
    SessionState,
    ToolState,
    TransportState,
)

# Formal docs use τ for the shared tape; in code we call it the run ledger.

__all__ = [
    "CtxState",
    "DpState",
    "GovState",
    "HitlHold",
    "InflightKind",
    "LifecycleState",
    "MemoryState",
    "ModelState",
    "Calls",
    "Facts",
    "Holds",
    "Ledger",
    "OutboundWait",
    "Peers",
    "QProduct",
    "ResultOutcome",
    "RunEvent",
    "RunLedger",
    "ScheduledEgress",
    "SessionState",
    "ToolState",
    "TransportState",
]


@dataclass
class RunLedger:
    """Ordered accepted facts for the current run: a handle on one :class:`~mas.runtime.kernel.ledger.Ledger` value.

    The value is replaced by every operation and never changed, so a step that is not committed is undone by putting
    the value it started from back (``mark`` and ``rewind``): no row is ever removed.
    """

    state: Ledger = Ledger()

    @classmethod
    def restore(cls, events: list[RunEvent], *, allocated_high: int, next_seq: int) -> RunLedger:
        """A ledger as a checkpoint held it, ids and sequence numbers included."""
        ledger = cls()
        ledger.state, _ = ledger_step(
            ledger.state, "restore", rows=tuple(events), allocated_high=allocated_high, next_seq=next_seq
        )
        return ledger

    def mark(self) -> Ledger:
        """The ledger as it is now: a value, which later operations do not change."""
        return self.state

    def rewind(self, mark: Ledger) -> None:
        """Put the ledger back to ``mark`` (what ``mark`` returned)."""
        self.state = mark

    @property
    def events(self) -> tuple[RunEvent, ...]:
        """The rows, in id order (a tuple: it is a value of the ledger, not a list to edit)."""
        return self.state.rows

    @property
    def allocated_high(self) -> int:
        """Highest correlation id handed out so far (0 if none)."""
        return self.state.allocated_high

    @property
    def records(self) -> tuple[RunEvent, ...]:
        """Alias for tests and trace replay."""
        return self.state.rows

    def allocate_correlation_id(self) -> int:
        self.state, cid = ledger_step(self.state, "alloc")
        return cid

    def max_seq(self) -> int:
        """Highest seq stamped so far (0 if the log is empty)."""
        return self.state.next_seq

    def since(self, seen_seq: int) -> list[RunEvent]:
        """Rows stamped after ``seen_seq``. Inflight sort does not hide them."""
        return [row for row in self.state.rows if row.seq > seen_seq]

    def latest(self) -> RunEvent | None:
        """Newest row by ``seq``, not list tail (inflight sort moves the tail)."""
        return latest(self.state)

    def append(self, record: RunEvent) -> None:
        self.state, _ = ledger_step(self.state, "append", row=record)

    def append_inflight(self, record: RunEvent) -> None:
        self.state, _ = ledger_step(self.state, "append_inflight", row=record)

    def interrupted(self, **args: Any) -> tuple[int, ...]:
        """The error rows of the calls a pause, an abort or an abandoned turn cut off; the ids it answered."""
        self.state, done = ledger_step(self.state, "interrupted", **args)
        return done

    def append_placeholder(
        self,
        *,
        text: str = "",
        next_step: str = "LLM_CALL",
        cid: int | None = None,
        tool_name: str = "",
        tool_arguments: dict | None = None,
        call_id: str = "",
        response_kind: str = "TOOL_RESULT",
    ) -> RunEvent:
        """Tool result for a call that did not run (skip, block, blacklist)."""
        self.state, row = ledger_step(
            self.state,
            "placeholder",
            text=text,
            next_step=next_step,
            cid=cid,
            tool_name=tool_name,
            tool_arguments=tool_arguments,
            call_id=call_id,
            response_kind=response_kind,
        )
        return row


# Where a field of the product state lives, declared per field (``metadata["scope"]``):
#   turn    - cleared by ``reset_turn_scope`` when a user input starts a turn, for every design pattern;
#   session - kept across turns;
#   flow    - machine and in-flight progress, moved only by transitions (idle between turns);
#   pattern - owned by the design pattern plugin, which sets it itself when a turn starts;
#   store   - a value of one of the stores (calls, holds, facts); each of its fields declares its own scope in the
#             store (``SCOPES``) and is moved by an operation of the store.
# A new field must name one: tests/test_state_scope.py fails otherwise.
_TURN = {"scope": "turn"}
_SESSION = {"scope": "session"}
_FLOW = {"scope": "flow"}
_PATTERN = {"scope": "pattern"}
_STORE = {"scope": "store"}

#: The name of every store field of the product state, and where it lives: (store field of ``QProduct``, field of the
#: store value). The names are the ones a design pattern of the first plugin API and a checkpoint know.
STORE_FIELDS: dict[str, tuple[str, str]] = {
    **{name: ("calls", at) for name, at in calls_store.FIELDS.items()},
    **{name: ("holds", at) for name, at in holds_store.FIELDS.items()},
    **{name: ("facts", at) for name, at in facts_store.FIELDS.items()},
}
#: The scope of each of them.
STORE_SCOPES: dict[str, str] = {**calls_store.SCOPES, **holds_store.SCOPES, **facts_store.SCOPES}
_STORES = {"calls": calls_store.CALLS, "holds": holds_store.HOLDS, "facts": facts_store.FACTS}


def scopes() -> dict[str, str]:
    """The scope of every field of the product state by the name it is known under (the store fields one by one)."""
    out = {f.name: str(f.metadata.get("scope")) for f in fields(QProduct) if f.metadata.get("scope") != "store"}
    return {**out, **STORE_SCOPES}


def _peer_property(name: str) -> property:
    """Read one peer state; it moves by an event (:meth:`QProduct.peer`), never by assignment."""
    return property(attrgetter(f"peers.{name}"), doc=f"The {name} peer state.")


def _store_property(name: str) -> property:
    """Read and write one field of a store under its old name (for a design pattern of the first plugin API).

    What is read cannot be changed in place (a tuple, a FrozenDict): a write goes through an operation of the store,
    here as ``set``; the kernel itself names the operation it means.
    """
    store, at = STORE_FIELDS[name]
    op = _STORES[store].step

    def write(self: Any, value: Any) -> None:
        setattr(self, store, op(getattr(self, store), "set", field=at, value=value)[0])

    return property(attrgetter(f"{store}.{at}"), write, doc=f"The {name} of the {store} store.")


@dataclass
class QProduct:
    ctrl: LifecycleState = field(default=LifecycleState.RUNNING, metadata=_SESSION)
    dp: DpState = field(default=DpState.IDLE, metadata=_FLOW)
    # The peer states (model, tool, ctx, memory, session, transport, control_phase, inflight_kind, obs_state,
    # gov_state): one value, moved by ``peer(event)`` through the table ``peers.yaml``. A checkpoint writes the ten
    # as keys of their own (``state_serialize``); the properties below read and write them one by one.
    peers: Peers = field(default=Peers(), metadata=_FLOW)
    scheduled_egress: ScheduledEgress = field(default="NONE", metadata=_FLOW)
    # The three stores. Each is a value moved by an operation of its table (``apply``); a checkpoint writes their
    # fields as keys of their own, under the names below (``state_serialize``).
    #   holds: the human answers pending, by request id: concurrent holds coexist and each resolves on its own.
    #   calls: the calls in flight and the tool calls of the reply being run.
    #   facts: what was offered, what is blacklisted, what a human already approved, the turn counters.
    holds: Holds = field(default=Holds(), metadata=_STORE)
    calls: Calls = field(default=Calls(), metadata=_STORE)
    facts: Facts = field(default=Facts(), metadata=_STORE)
    # The session's running spec as of the last step (not part of the snapshot: the session keeps it).
    # Governance reads it to tell a tool or peer that was never declared from one that is declared but unavailable.
    running_spec: dict | None = field(default=None, repr=False, compare=False, metadata=_SESSION)
    dp_data: dict = field(default_factory=dict, metadata=_PATTERN)

    model = _peer_property("model")
    tool = _peer_property("tool")
    ctx = _peer_property("ctx")
    memory = _peer_property("memory")
    session = _peer_property("session")
    transport = _peer_property("transport")
    control_phase = _peer_property("control_phase")
    inflight_kind = _peer_property("inflight_kind")
    obs_state = _peer_property("obs_state")
    gov_state = _peer_property("gov_state")

    def mark(self, *, deep: bool = False) -> QProduct:
        """The state as it is now. Every field is a value that nothing changes, so a mark shares them.

        ``deep`` also copies the data of the pattern (the running spec is shared: it is large and read-only): a
        pattern of the first plugin API changes it in place, one that ``decide`` returns a new value.
        """
        new = object.__new__(QProduct)
        new.__dict__.update(self.__dict__)
        if deep and self.dp_data:
            new.dp_data = copy.deepcopy(self.dp_data, memo={id(self.running_spec): self.running_spec})
        return new

    def rewind(self, mark: QProduct) -> None:
        """Put the state back to ``mark`` (what :meth:`mark` returned), in place: holders of it see the rollback."""
        self.__dict__.update(mark.__dict__)

    def peer(self, event: str, **args: Any) -> None:
        """Move the peer states by an event of the table ``peers.yaml`` (the one way the kernel changes them)."""
        self.peers = peers_step(self.peers, event, **args)

    def apply(self, store: str, op: str, /, **args: Any) -> Any:
        """Move a store by an operation of its table (the one way the kernel changes it); returns its answer."""
        value, answer = _STORES[store].ops[op].run(getattr(self, store), **args)
        setattr(self, store, value)
        return answer


for _name in STORE_FIELDS:
    setattr(QProduct, _name, _store_property(_name))
del _name


def reset_turn_scope(q: QProduct) -> None:
    """Put every turn-scoped field of ``q`` back to its initial value."""
    for f in _TURN_FIELDS:
        setattr(q, f.name, f.default_factory() if f.default_factory is not MISSING else f.default)
    q.apply("facts", "turn_started")


_TURN_FIELDS = [f for f in fields(QProduct) if f.metadata.get("scope") == "turn"]
_FLOW_FIELDS = [f for f in fields(QProduct) if f.metadata.get("scope") == "flow" and f.name != "peers"]


def end_turn(q: QProduct, *, keep_holds: bool = False) -> None:
    """A turn ended (answer, block, terminate, pause): put every flow-scoped field back to its default.

    The kernel is idle between turns, so nothing that moves a call along (waits, held approvals,
    pending tool, machine states) may outlive one. Turn and session fields are not touched here.
    The governance machine's ERROR is the one thing kept, so the failure of a plugin that raised stays visible
    after the turn it ended. It is not a latch: the next turn starts from IDLE and evaluates the plugins again.

    ``keep_holds`` is for a pause: the human answers still pending survive it (see ``restore_holds``). The rest of
    a batch whose call is held belongs to the held state: it runs after the held call.
    """
    held = q.holds.by_id if keep_holds else FrozenDict()
    for f in _FLOW_FIELDS:
        setattr(q, f.name, f.default_factory() if f.default_factory is not MISSING else f.default)
    q.apply("holds", "ended", keep=bool(held))
    q.apply("calls", "ended", held=tuple((h.request_id, h.pending_schedule) for h in held.values()))
    q.apply("facts", "turn_ended")
    q.peer("turn_ended")  # every peer at rest; a governance that failed stays failed
    if held:
        restore_holds(q, held)


def restore_holds(q: QProduct, holds: dict[int, HitlHold]) -> None:
    """Put pending human answers back on an otherwise idle state, coherent with their kind.

    A hold is a gov-machine wait: gov is HITL_PENDING, each hold has its HITL wait (the ``calls`` store made them
    when the turn ended), the dp waits on ingress and a held tool call keeps the tool machine in WAIT_GOV with the
    control pipeline at AUTHZ.
    """
    q.apply("holds", "set", field="by_id", value=holds)
    q.dp = DpState.AWAITING_INGRESS
    q.peer("holds_restored", egress=any(not hold.is_ingress for hold in holds.values()))
