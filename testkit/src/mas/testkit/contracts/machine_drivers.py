#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""How the real code is fed the inputs of a machine table and read back.

A driver is one fresh real object. ``apply(input)`` gives it the input and returns ``(output, accepted)``;
``visible()`` is what of it the table observes; ``close()`` releases it. The names of the outputs are the table's.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from mas.testkit.contracts.pattern_seam import around
from mas.testkit.machines import activation as activation_table


class ActivationDriver:
    """The slot of the activation machine of the standard library (``lib/comm/activation.py``), as the host holds it."""

    native = True  # the slot takes every step through the engine

    def __init__(self, bound: int = activation_table.BOUND) -> None:
        from mas.library.standard.lib.comm.activation import Activation

        self.slot = Activation()
        self.bound = bound

    def apply(self, inp: str) -> tuple[str, bool]:
        from mas.library.standard.lib.comm.activation import Refused

        try:
            return self.slot.on(inp, limit=self.bound), True
        except Refused:
            return "refuse", False

    def visible(self) -> dict[str, Any]:
        return {"turns": self.slot.turns, "open": self.slot.open, "state": self.slot.state}

    def internals(self) -> dict[str, Any]:
        """Everything the slot object holds: the state tuple of the spec, and whatever a subclass adds."""
        held = {
            n: getattr(self.slot, n)
            for c in type(self.slot).__mro__
            for n in getattr(c, "__slots__", ())
            if hasattr(self.slot, n)
        }
        return {name: repr(value) for name, value in {**held, **getattr(self.slot, "__dict__", {})}.items()}

    def close(self) -> None:
        return None


class TimerInboxDriver:
    """The inbox host of the standard library with its clock in our hand and the messages it would queue recorded.

    ``fire`` is the due notice of the timer armed last; ``stale`` is the one of a timer that was replaced (or a notice
    nobody armed). The delay is far away, so the host's own scheduling never fires in the middle of a check.
    """

    native = True  # the host takes its timer steps through the engine
    stepped_by = ("host_flow",)  # its timers, messages and slot are one table, ``host_flow``: the steps are seen there
    AGENT, SESSION, FAR = "agent-a", "s1", 10**6

    def __init__(self) -> None:
        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.receive_api.inbox import Inbox

        self.now = 1_000.0
        self.sent: list[str] = []
        self.host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), clock=lambda: self.now)
        self.host.put = lambda env: self.sent.append(env.body)
        self.last: dict[str, object] = {}
        self.old: dict[str, object] = {}

    def _token(self, ident: str) -> object | None:
        with self.host._lock:
            entry = self.host._timers.get((self.AGENT, self.SESSION, ident))
        return entry[1] if entry else None

    def apply(self, inp: str) -> tuple[str, bool]:
        verb, _, ident = inp.partition("_")
        key = (self.AGENT, self.SESSION, ident)
        if verb == "arm":
            before = self._token(ident)
            if not self.host.set_timer(*key, self.FAR):
                return "refuse", False
            after = self._token(ident)
            if before is not None and after is not before:
                self.old[ident] = before
            self.last[ident] = after
            return ("armed" if before is None else "replaced" if after is not before else "kept"), True
        if verb == "cancel":
            return ("cancelled" if self.host.cancel_timer(*key) else "unknown"), True
        token = (self.last if verb == "fire" else self.old).get(ident) or object()
        sent = len(self.sent)
        self.host._fire_timer(key, token)
        return ("message" if len(self.sent) > sent else "ignored"), True

    def visible(self) -> dict[str, Any]:
        armed = self.host.timers_of(self.AGENT, self.SESSION)
        return {ident: "armed" if ident in armed else "off" for ident in ("a", "b")}

    def internals(self) -> dict[str, Any]:
        """What the host keeps for its timers and its slots: the due times, not the tokens or the counters of events."""
        with self.host._lock:
            timers = sorted((k, at) for k, (at, _token) in self.host._timers.items())
        return {"timers": timers, "slots": len(self.host._slots), "paused": len(self.host._paused)}

    def timed(self) -> list[str]:
        """What a host does with the real clock, by itself: a due timer puts its message once and is gone, a replaced
        one never fires, a cancelled one never fires, and timers come due in the order of their due times."""
        import time

        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.receive_api.inbox import Inbox

        host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox())
        sent: list[str] = []
        host.put = lambda env: sent.append(env.body)
        who = (self.AGENT, self.SESSION)

        def wait(count: int, limit: float = 3.0) -> bool:
            end = time.monotonic() + limit
            while len(sent) < count and time.monotonic() < end:
                time.sleep(0.005)
            return len(sent) >= count

        bad: list[str] = []
        try:
            host.set_timer(*who, "a", 0.05)
            if not wait(1) or sent != ["a"]:
                bad.append(f"a timer armed for 0.05 s put {sent} within 3 s")
            time.sleep(0.05)
            if sent != ["a"] or host.timers_of(*who):
                bad.append(f"a timer that fired put {sent} and is still armed: {host.timers_of(*who)}")
            sent.clear()
            host.set_timer(*who, "a", 0.3)  # replaced: the first due time must never fire
            host.set_timer(*who, "a", 0.05)
            wait(1)
            time.sleep(0.4)
            if sent != ["a"]:
                bad.append(f"a timer replaced before it was due put {sent}, one message was due")
            sent.clear()
            host.set_timer(*who, "b", 0.1)
            host.cancel_timer(*who, "b")
            time.sleep(0.3)
            if sent:
                bad.append(f"a timer cancelled before it was due put {sent}")
            host.set_timer(*who, "late", 0.25)
            host.set_timer(*who, "soon", 0.05)
            wait(2)
            if sent != ["soon", "late"]:
                bad.append(f"two timers came due in the order {sent}, not the order of their due times")
        finally:
            host.close()
        return bad

    def close(self) -> None:
        self.host.close()


class HostFlowDriver:
    """The inbox host of the standard library as a whole: its worker, its slot, its queue and its timers, with a turn
    the check holds open until the table says it ends.

    A message is an ``inform`` (queued; a call would run in the sender's turn). A turn is a function that records the
    text it was given and waits for ``end``. The clock is in our hand and the delay is far, so the host never fires
    a timer by itself; ``fire`` is the due notice of the timer armed last. Nothing is waited for by the clock: the
    driver waits for the event the host owes after the input (the worker takes a message, a turn begins, the slot
    goes idle) and gives up after ``LIMIT`` seconds, which the table then reports as a state or an output it does not
    have, so a lost wake-up is a failure and not a hang.
    """

    AGENT, SESSION, FAR, LIMIT = "agent-a", "s1", 10**6, 30.0

    def __init__(self) -> None:
        import threading

        from mas.library.standard.lib.comm.mailbox import SessionTurnMailbox
        from mas.library.standard.lib.comm.receive_host import ReceiveHost
        from mas.library.standard.plugins.receive_api.inbox import Inbox

        self.cond = threading.Condition()
        self.gate = threading.Semaphore(0)
        self.entered: list[str] = []
        self.sent = 0
        self.last: object | None = None
        self.old: object | None = None
        self.host = ReceiveHost(SessionTurnMailbox(), server=True, plugin=Inbox(), clock=lambda: 1_000.0)
        self.host.bind(self.AGENT, self.SESSION, self._turn)
        self.host.start_worker(self.AGENT, self.SESSION)

    def _turn(self, text: str) -> str:
        with self.cond:
            self.entered.append(text)
            self.cond.notify_all()
        self.gate.acquire(timeout=10)
        with self.cond:
            self.cond.notify_all()
        return text

    # ---- what the host shows ----
    def _slot(self) -> str:
        return self.host._state((self.AGENT, self.SESSION, ""))

    def _pending(self) -> int:
        return len(self.host.view(self.AGENT, self.SESSION).pending)

    def _puts(self) -> int:
        """Messages the host has admitted so far (its own event log)."""
        return sum(1 for e in list(self.host.events) if e.kind == "put")

    def _armed(self) -> bool:
        return "a" in self.host.timers_of(self.AGENT, self.SESSION)

    def _token(self) -> object | None:
        with self.host._lock:
            entry = self.host._timers.get((self.AGENT, self.SESSION, "a"))
        return entry[1] if entry else None

    def _wait(self, ready: Any) -> None:
        import time

        end = time.monotonic() + self.LIMIT
        with self.cond:
            while not ready() and time.monotonic() < end:
                self.cond.wait(timeout=0.005)

    def _message(self, before: int, idle: bool) -> str:
        """After a message was put: an idle slot begins a turn on it, a busy one queues it."""
        if idle:
            self._wait(lambda: len(self.entered) > before)
            return "begin" if len(self.entered) > before else "lost"
        return "queued"

    # ---- the inputs ----
    def apply(self, inp: str) -> tuple[str, bool]:
        before, idle = len(self.entered), self._slot() == "idle"
        if inp == "arm":
            was = self._token()
            if not self.host.set_timer(self.AGENT, self.SESSION, "a", self.FAR):
                return "refuse", False
            now = self._token()
            if was is not None:
                self.old = was
            self.last = now
            return ("armed" if was is None else "replaced"), True
        if inp == "cancel":
            return ("cancelled" if self.host.cancel_timer(self.AGENT, self.SESSION, "a") else "unknown"), True
        if inp in ("fire", "stale"):
            token = self.last if inp == "fire" else self.old
            puts = self._puts()
            self.host._fire_timer((self.AGENT, self.SESSION, "a"), token or object())
            return (self._message(before, idle) if self._puts() > puts else "ignored"), True  # what the host did
        if inp == "msg":
            from mas.runtime.contracts.receive_api import Envelope

            self.sent += 1
            self.host.put(
                Envelope(
                    id=f"m{self.sent}",
                    session=self.SESSION,
                    sender="peer",
                    recipient=self.AGENT,
                    sent_at=1.0,
                    body=f"m{self.sent}",
                    fields={"intent": "inform"},
                    headers={},
                )
            )
            return self._message(before, idle), True
        if inp == "end":
            waiting = self._pending() > 0
            self.gate.release()
            if waiting:  # the worker must take what waits as the next turn
                self._wait(lambda: len(self.entered) > before)
                return ("batch" if len(self.entered) > before else "lost"), True
            self._wait(lambda: self._slot() == "idle")
            return ("drain" if self._slot() == "idle" else "lost"), True
        raise ValueError(inp)

    def visible(self) -> dict[str, Any]:
        return {"timer": "armed" if self._armed() else "off", "queued": self._pending(), "slot": self._slot()}

    def internals(self) -> dict[str, Any]:
        """What the host keeps for its timers and slots: the due times, not the tokens or the counters of events."""
        with self.host._lock:
            timers = sorted((k, at) for k, (at, _token) in self.host._timers.items())
        return {"timers": timers, "slots": len(self.host._slots), "paused": len(self.host._paused)}

    def close(self) -> None:
        for _ in range(8):
            self.gate.release()
        self.host.close()


class _BatchGovernance:
    """Allows every call but the one named ``h``, which it holds for a human."""

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:  # noqa: ARG002
        from mas.runtime.kernel.coupling import GovDecision

        if intent.op == "TOOL_CALL" and intent.tool_name == "h":
            return GovDecision.HITL, "kit", "ask a human"
        return GovDecision.ALLOW, "kit", "ok"


class DpBatchDriver:
    """The kernel after the model asked for three tools in one reply (``a``, ``h``, ``c``), governance holding ``h``.

    ``a`` runs at once, ``h`` waits for a human, ``c`` is queued behind it. The inputs are the returns of the calls
    that run, the human's answer to ``h`` and the lifecycle; the driver gives each return the correlation id of its
    call and reads what the kernel keeps back as the table's variables (the call each wait belongs to is the tool of
    the step that asked for it).
    """

    def __init__(self, subject: Any) -> None:
        from mas.runtime.schema.ingress import (
            CtxAssemblyComplete,
            EngineIoReturn,
            ToolCallSpec,
            UserInputReceived,
        )
        from mas.testkit.contracts import design_pattern_world as world

        self.inst = world.instance(
            subject, egress_governance_plugin=_BatchGovernance(), hitl_once_per_turn=True, parallel_tool_calls=True
        )
        self.kernel = self.inst.kernel
        self.cids: dict[str, int] = {}
        self.kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
        self.kernel.transition(CtxAssemblyComplete())
        cid = self.kernel.q.outbound_waits[0].correlation_id
        self._go(
            EngineIoReturn(
                correlation_id=cid,
                response_kind="MODEL_TEXT",
                next_step="PARALLEL_TOOL_CALLS",
                parallel_tools=tuple(ToolCallSpec(tool_name=n) for n in ("a", "h", "c")),
                offered_tools=["a", "h", "c"],
            )
        )
        from mas.runtime.machines.gov import gov_first_hold_id

        self.cids["h"] = gov_first_hold_id(self.kernel.q)  # the held call runs under the id of its request

    def _go(self, event: Any) -> str:
        result = self.kernel.transition(event)
        for cid, (name, _args) in self.kernel.q.pending_tools_by_cid.items():  # the call each id belongs to
            self.cids[name] = cid
        return DpSchedulerDriver._output(list(result.egress))

    def _cid(self, name: str) -> int:
        """The correlation id of call ``name``: ``a`` and ``h`` are known; ``c`` is the tool wait nobody else owns."""
        if name != "c":
            return self.cids[name]
        own = {self.cids.get("a"), self.cids.get("h")}
        mine = [w.correlation_id for w in self.kernel.q.outbound_waits if w.correlation_id not in own]
        return mine[0] if mine else -1

    def apply(self, inp: str) -> tuple[str, bool]:
        from mas.runtime.machines.gov import gov_first_hold_id
        from mas.runtime.schema.hitl import HitlResolveChoice
        from mas.runtime.schema.ingress import (
            EngineIoReturn,
            HitlResolve,
            LifecycleAbort,
            LifecyclePause,
            LifecycleResume,
        )

        if inp.endswith("_result"):
            cid = self._cid(inp[0])
            event: Any = EngineIoReturn(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="r")
        elif inp in ("allow", "skip", "block"):
            choice = {
                "allow": HitlResolveChoice.ALLOW,
                "skip": HitlResolveChoice.SKIP,
                "block": HitlResolveChoice.BLOCK,
            }
            event = HitlResolve(request_id=gov_first_hold_id(self.kernel.q), resolution=choice[inp])
        else:
            event = {"pause": LifecyclePause, "resume": LifecycleResume, "abort": LifecycleAbort}[inp]()
        return self._go(event), True

    def visible(self) -> dict[str, Any]:
        q = self.kernel.q
        waits = {w.correlation_id: str(w.op).split(".")[-1] for w in q.outbound_waits}
        if q.dp.value == "IDLE":
            turn = "idle"
        elif "LLM_CALL" in waits.values():
            turn = "model"
        else:
            turn = "open"

        def call(name: str) -> str:
            return "inflight" if self.cids.get(name) in waits else "done"

        queued = {t["tool_name"] if isinstance(t, dict) else getattr(t, "tool_name", "") for t in q.queued_tools}
        hold = "done"
        for held in q.hitl_holds.values():
            answer = str((held.deferred or {}).get("resolution", "")).upper()
            hold = {"ALLOW": "allowed", "SKIP": "skipped", "BLOCK": "blocked"}.get(answer, "held")
        if turn == "idle":
            a = h = c = "gone"
        else:
            a, h = call("a"), hold if hold != "done" else call("h")
            own = {self.cids.get("a"), self.cids.get("h")}
            tools = {cid for cid, op in waits.items() if op == "TOOL_CALL"}
            c = "queued" if "c" in queued else "inflight" if tools - own - {None} else "done"
        return {"a": a, "h": h, "c": c, "ctrl": str(q.ctrl.value).lower(), "turn": turn}

    def close(self) -> None:
        return None


class _RetryOnceForB:
    """Asks for a retry the first time it sees the call ``b``; allows everything else."""

    def __init__(self) -> None:
        self.n = 0

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:  # noqa: ARG002
        from mas.runtime.kernel.coupling import GovDecision

        if intent.op == "TOOL_CALL" and intent.tool_name == "b":
            self.n += 1
            if self.n == 1:
                return GovDecision.RETRY, "kit", "again"
        return GovDecision.ALLOW, "kit", "ok"


class DpBatchRetryDriver:
    """The kernel after the model asked for three tools in one reply, governance asking to retry ``b`` once.

    ``sent`` counts the engine calls the batch made: a retried call dropped is two, one run again is four.
    """

    def __init__(self, subject: Any) -> None:
        from mas.runtime.schema.ingress import (
            CtxAssemblyComplete,
            EngineIoReturn,
            ToolCallSpec,
            UserInputReceived,
        )
        from mas.testkit.contracts import design_pattern_world as world

        self.inst = world.instance(
            subject, egress_governance_plugin=_RetryOnceForB(), parallel_tool_calls=True, max_gov_retries=2
        )
        self.kernel = self.inst.kernel
        self.sent = 0
        self.kernel.transition(UserInputReceived(user_turn_id="t1", text="hi"))
        self.kernel.transition(CtxAssemblyComplete())
        cid = self.kernel.q.outbound_waits[0].correlation_id
        self._go(
            EngineIoReturn(
                correlation_id=cid,
                response_kind="MODEL_TEXT",
                next_step="PARALLEL_TOOL_CALLS",
                parallel_tools=tuple(ToolCallSpec(tool_name=n, tool_arguments={"n": n}) for n in ("a", "b", "c")),
                offered_tools=["a", "b", "c"],
            )
        )

    def _go(self, event: Any) -> str:
        result = self.kernel.transition(event)
        self.sent += sum(
            type(e).__name__ == "InvokeEngineIo" and getattr(e, "op", "") == "TOOL_CALL" for e in result.egress
        )
        return DpSchedulerDriver._output(list(result.egress))

    def _cid(self, name: str) -> int:
        for cid, (tool, _args) in self.kernel.q.pending_tools_by_cid.items():
            if tool == name:
                return cid
        return DpSchedulerDriver.STALE

    def apply(self, inp: str) -> tuple[str, bool]:
        from mas.runtime.schema.ingress import EngineIoReturn, LifecycleAbort, LifecyclePause, LifecycleResume

        if inp.endswith("_result"):
            event: Any = EngineIoReturn(
                correlation_id=self._cid(inp[0]), response_kind="TOOL_RESULT", next_step="LLM_CALL", text="r"
            )
        else:
            event = {"pause": LifecyclePause, "resume": LifecycleResume, "abort": LifecycleAbort}[inp]()
        return self._go(event), True

    def visible(self) -> dict[str, Any]:
        q = self.kernel.q
        waits = {w.correlation_id: str(w.op).split(".")[-1] for w in q.outbound_waits}
        names = [name for cid, (name, _a) in q.pending_tools_by_cid.items() if cid in waits]
        if q.dp.value == "IDLE":
            turn = "idle"
            self.sent = 0
        elif "LLM_CALL" in waits.values():
            turn = "model"
        else:
            turn = "open"
        state = {n: "gone" if turn == "idle" else "inflight" if n in names else "done" for n in "abc"}
        own = all(args == {"n": name} for cid, (name, args) in q.pending_tools_by_cid.items() if cid in waits)
        return {
            **state,
            "args": "own" if own else "mixed",
            "retries": q.gov_retry_count,
            "sent": self.sent,
            "ctrl": str(q.ctrl.value).lower(),
            "turn": turn,
        }

    def close(self) -> None:
        return None


def _pattern_fails(*_args: Any) -> Any:
    raise RuntimeError("the pattern fails")


def _answer_kind(resolution: Any) -> str:
    """A kept human answer, as the table tells it apart: a SCHEDULE is an ALLOW (``ALLOW`` and ``SCHEDULE`` run the
    held call alike), so the choice the human typed is not hidden state."""
    text = str(getattr(resolution, "value", resolution))
    return "ALLOW" if text == "SCHEDULE" else text


class _Governance:
    """The egress governance of the kernel under check: it allows, blocks the model call or holds the tool call."""

    mode = "allow"

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:  # noqa: ARG002
        from mas.runtime.kernel.coupling import GovDecision

        if self.mode == "block_llm" and intent.op == "LLM_CALL":
            return GovDecision.BLOCK, "kit", "blocked"
        if self.mode == "hold_tool" and intent.op == "TOOL_CALL":
            return GovDecision.HITL, "kit", "ask a human"
        if self.mode == "hold_llm" and intent.op == "LLM_CALL":
            return GovDecision.HITL, "kit", "ask a human"
        if self.mode == "end_llm" and intent.op == "LLM_CALL":
            return GovDecision.TERMINATE, "kit", "end the session"
        return GovDecision.ALLOW, "kit", "ok"


class DpSchedulerDriver:
    """The kernel under a design pattern, fed the events of the scheduler table one by one.

    An event that answers a call carries the correlation id of the call the kernel waits on (a made-up one when it
    waits on none), so ``stale`` is a return nobody waits for. The governance double is told what to do with the next
    call by the input (``ctx_blocked`` blocks the model call, ``llm_tool_held`` holds the tool call), then allows again.
    """

    STALE = 999_999
    GOVERNED = {
        "ctx_blocked": "block_llm",
        "llm_tool_held": "hold_tool",
        "ctx_held": "hold_llm",
        "ctx_ended": "end_llm",
    }

    def __init__(self, subject: Any, *, fold_noop: bool = False) -> None:
        from mas.testkit.contracts import design_pattern_world as world

        self.gov = _Governance()
        self.inst = world.instance(subject, egress_governance_plugin=self.gov, hitl_once_per_turn=True)
        self.turns = 0
        self.asked: list[int] = []  # the correlation ids of the calls the kernel has waited on, first to last
        self.fold_noop = fold_noop  # a pattern may ignore an event with no egress or with a NoOp: both are "none"

    def _waits(self) -> list:
        return list(self.inst.kernel.q.outbound_waits)

    def _event(self, inp: str) -> Any:
        from mas.runtime.machines.gov import gov_first_hold_id
        from mas.runtime.schema.hitl import HitlResolveChoice
        from mas.runtime.schema.ingress import (
            CtxAssemblyComplete,
            EngineIoReturn,
            HitlResolve,
            LifecycleAbort,
            LifecyclePause,
            LifecycleResume,
            OperatorSteerReceived,
            UserInputReceived,
        )

        waits = self._waits()
        self.asked += [w.correlation_id for w in waits if w.correlation_id not in self.asked]
        cid = waits[0].correlation_id if waits else self.STALE

        def ret(kind: str, step: str, **kw: Any) -> EngineIoReturn:
            return EngineIoReturn(correlation_id=cid, response_kind=kind, next_step=step, **kw)

        def human(choice: Any) -> HitlResolve:
            return HitlResolve(request_id=gov_first_hold_id(self.inst.kernel.q), resolution=choice)

        self.turns += 1
        events = {
            "user": lambda: UserInputReceived(user_turn_id=f"t{self.turns}", text="hi"),
            "steer": lambda: OperatorSteerReceived(steer_id=f"s{self.turns}", context_text="again"),
            "ctx": CtxAssemblyComplete,
            "llm_stop": lambda: ret("MODEL_TEXT", "STOP", text="answer"),
            "llm_tool": lambda: ret("MODEL_TEXT", "TOOL_CALL", tool_name="t"),
            "llm_error": lambda: ret("ERROR", "STOP", text="down", failure_class="transient"),
            "tool_result": lambda: ret("TOOL_RESULT", "LLM_CALL", text="result"),
            "tool_error": lambda: ret("ERROR", "STOP", text="down", failure_class="transient"),
            "stale": lambda: EngineIoReturn(correlation_id=self.STALE, response_kind="MODEL_TEXT", next_step="STOP"),
            # the return of the first call the kernel asked, answered long ago
            "late": lambda: EngineIoReturn(
                correlation_id=self.asked[0] if self.asked else self.STALE, response_kind="MODEL_TEXT", next_step="STOP"
            ),
            "hitl_allow": lambda: human(HitlResolveChoice.ALLOW),
            "hitl_schedule": lambda: human(HitlResolveChoice.SCHEDULE),
            "hitl_skip": lambda: human(HitlResolveChoice.SKIP),
            "hitl_block": lambda: human(HitlResolveChoice.BLOCK),
            "hitl_terminate": lambda: human(HitlResolveChoice.TERMINATE),
            "hitl_unknown": lambda: HitlResolve(request_id=self.STALE, resolution=HitlResolveChoice.ALLOW),
            "pause": LifecyclePause,
            "resume": LifecycleResume,
            "abort": LifecycleAbort,
        }
        events["steer_mid"] = events["steer_held"] = events["steer"]
        events["ctx_blocked"] = events["ctx_held"] = events["ctx_ended"] = events["ctx"]
        events["user_fails"] = events["user"]
        events["llm_tool_held"] = events["llm_tool"]
        return events[inp]()

    @staticmethod
    def _output(egress: list) -> str:
        names = {
            "RequestCtxAssembly": "ask_ctx",
            "EmitClientResponse": "answer",
            "EmitHitlRequest": "ask_human",
            "NoOp": "noop",
            "RaiseBoundaryError": "error",
        }
        engine = {"LLM_CALL": "call_llm", "TOOL_CALL": "call_tool"}
        out = [
            engine.get(getattr(e, "op", ""), "call_other")
            if type(e).__name__ == "InvokeEngineIo"
            else names.get(type(e).__name__, type(e).__name__)
            for e in egress
        ]
        out = [o for i, o in enumerate(out) if i == 0 or o != out[i - 1]]  # a step's NoOps are one
        return "+".join(out) or "none"

    def apply(self, inp: str) -> tuple[str, bool]:
        event = self._event(inp)
        self.gov.mode = self.GOVERNED.get(inp, "allow")
        pattern = self.inst.kernel.plugin
        failing = around(only=pattern, handle=_pattern_fails) if inp == "user_fails" else nullcontext()
        try:
            with failing:  # the pattern raises while it takes the text, this once
                result = self.inst.kernel.transition(event)
        finally:
            self.gov.mode = "allow"
        out = self._output(list(result.egress))
        if self.fold_noop and out == "noop" and inp not in ("pause", "resume", "abort"):
            out = "none"
        return out, True

    #: What the kernel keeps that a state of the table should determine. Left out: correlation ids, the last tool asked
    #: for, and the sub-machines of context, memory, session, model, tool and transport (bookkeeping of the call).
    KEPT = (
        "ctrl",
        "dp",
        "gov_state",
        "obs_state",
        "scheduled_egress",
        "hitl_block_committed",
        "hitl_gov_override",
        "hitl_skip_committed",
        "hitl_results_approved_turn",
        "hitl_tools_approved_turn",
        "gov_retry_count",
        "tool_blacklist",
        "parallel_tool_batch",
        "queued_tools",
    )

    def internals(self) -> dict[str, Any]:
        from mas.runtime.edge.state_serialize import q_product_to_dict

        q = q_product_to_dict(self.inst.kernel.q)
        kept = {name: q[name] for name in self.KEPT}
        kept["holds"] = sorted(
            (h["tool_name"], h["pending_schedule"], _answer_kind((h.get("deferred") or {}).get("resolution", "")))
            for h in q["hitl_holds"].values()
        )
        kept["waits"] = sorted((w["kind"], w["op"]) for w in q["outbound_waits"])
        return kept

    def visible(self) -> dict[str, Any]:
        q = self.inst.kernel.q
        kinds = {"LLM_CALL": "llm", "TOOL_CALL": "tool"}
        ops = [kinds.get(str(w.op).split(".")[-1], "other") for w in q.outbound_waits]
        wait = "none" if not ops else ops[0] if len(set(ops)) == 1 and len(ops) == 1 else "many"
        hold = "none"
        for held in q.hitl_holds.values():  # an answer given while paused is kept in the hold until the resume
            answer = str((held.deferred or {}).get("resolution", "")).upper()
            hold = {
                "ALLOW": "allowed",
                "SCHEDULE": "allowed",
                "SKIP": "skipped",
                "BLOCK": "blocked",
                "TERMINATE": "terminated",
            }.get(answer, "held")
        return {"phase": q.dp.value, "wait": wait, "hold": hold, "ctrl": str(q.ctrl.value).lower()}

    def close(self) -> None:
        return None


class ChildrenDriver:
    """The spawn ledger and the children of an agent, through the context facade an engine tool is given.

    The ledger and the facade are the real ones (``MaterializedEngineToolContext`` over a ``SpawnLedger``); only what
    would run a child's turn is a stub, and a child is a bare instance. ``stop`` and ``run`` go to the child spawned
    last. ``spawn_deep`` is a spawn from a parent already at the depth ceiling.
    """

    DEPTH = 3

    def __init__(self, bound: int = 3) -> None:
        import asyncio

        from mas.testkit.contracts.engine_tool_provider import _facade

        self.bound = bound
        self.loop = asyncio.new_event_loop()
        self.ctx = _facade(spawns=bound, depth=self.DEPTH)
        self.ids: list[str] = []

    def _spawn(self, ctx: Any) -> str:
        return ctx.spawn_instance({}, template_id="t")

    def apply(self, inp: str) -> tuple[str, bool]:
        from mas.runtime.contracts.engine_tools import EngineToolBudgetExceeded
        from mas.testkit.contracts.engine_tool_provider import _facade

        if inp in ("spawn", "spawn_deep"):
            ctx = self.ctx if inp == "spawn" else _facade(spawns=self.bound, depth=self.DEPTH, parent_depth=self.DEPTH)
            try:
                child = self._spawn(ctx)
            except EngineToolBudgetExceeded:
                return "refuse", False
            self.ids.append(child)
            return "spawned", True
        if inp == "run":
            self.loop.run_until_complete(self.ctx.arun_turn(self.ids[-1], "task"))
            return "answer", True
        if not self.ids:
            self.ctx.teardown_instance("nobody")
            return "unknown", True
        self.ctx.teardown_instance(self.ids.pop())
        return "stopped", True

    def visible(self) -> dict[str, Any]:
        return {"live": len(self.ctx.materialized.instances), "spawned": self.ctx.ledger.spawn_count("s")}

    def internals(self) -> dict[str, Any]:
        """The ledger and the facade by counts: which ids are alive depends on the path, how many does not."""
        ledger = self.ctx.ledger
        return {
            "children": len(self.ctx._children),
            "registered": len(self.ctx.materialized.bus.registered),
            "depths": sorted(ledger._agent_depth.values()),
            "minted": sum(ledger._sequence.values()),
            "deepest": ledger.current_depth("s"),
        }

    def close(self) -> None:
        self.loop.close()


def _wallet_scheme() -> Any:
    """A wallet of the kit that declares ``describe``, ``revoke`` and ``delegate`` and no other operation."""
    from collections.abc import Mapping, Sequence

    from mas.library.standard.lib.identity.contract import (
        Delegation,
        Delegator,
        Describer,
        Evidence,
        IdentityError,
        IdentityInfo,
        IdentityScheme,
        PresentRequest,
        PublicView,
        Revoker,
    )

    class KitWallet(IdentityScheme, Describer, Revoker, Delegator):
        scheme = "kit_wallet"
        capabilities = frozenset({"describe", "revoke", "delegate"})
        PARAMS_SCHEMA: Mapping[str, Any] = {"type": "object"}

        def __init__(self) -> None:
            self.listed: list[IdentityInfo] = [
                IdentityInfo(id="w0", kind="agent", subject="", labels=[], status="active")
            ]

        @classmethod
        def from_spec(cls, params: Mapping[str, Any]) -> Any:
            return cls()

        def identities(self) -> Sequence[IdentityInfo]:
            return [IdentityInfo(**info) for info in self.listed]

        def select(self, req: PresentRequest) -> str | None:
            return "w0"

        async def present(self, req: PresentRequest) -> Evidence:
            raise IdentityError("unsatisfiable", "kit_wallet_presents_nothing")

        async def describe(self, ref: str) -> PublicView:
            return PublicView(facts={"id": ref})

        async def revoke(self, ref: str) -> None:
            for info in self.listed:
                if info["id"] == ref:
                    if info["status"] == "revoked":
                        raise IdentityError("revoked")
                    info["status"] = "revoked"

        async def delegate(self, delegation: Delegation) -> IdentityInfo:
            child = IdentityInfo(
                id=f"w{len(self.listed)}",
                kind="delegated",
                subject="",
                labels=[],
                status="active",
                parent=delegation["identity"],
            )
            self.listed.append(child)
            return IdentityInfo(**child)

    return KitWallet()


class WalletDriver:
    """The wallet's door (``Caller``) over a small wallet of the kit that declares ``describe``, ``revoke`` and
    ``delegate``. ``revoke`` takes the newest identity not revoked, the original one last; ``delegate`` and ``describe``
    go through the original one; ``sign`` is an operation the scheme did not declare."""

    def __init__(self, held: int = 3) -> None:
        import asyncio

        from mas.library.standard.lib.identity.caller import Caller

        self.loop = asyncio.new_event_loop()
        self.scheme = _wallet_scheme()
        self.caller = Caller("kit", self.scheme)

    def _listed(self) -> list[str]:
        return [info["id"] for info in self.caller.identities()]

    def apply(self, inp: str) -> tuple[str, bool]:
        from mas.library.standard.lib.identity.contract import IdentityError

        run = self.loop.run_until_complete
        try:
            if inp == "delegate":
                run(self.caller.delegate({"identity": "w0"}))
                return "delegated", True
            if inp == "describe":
                run(self.caller.describe("w0"))
                return "view", True
            if inp == "sign":
                run(
                    self.caller.sign(
                        {"record": "kit", "audience": {"protocol": "", "target": ""}, "task": "", "now": 0}
                    )
                )
                return "signed", True
            live = [i for i in self._listed() if not self.caller.is_revoked(i)]
            before = len(live)
            try:
                run(self.caller.revoke(live[-1] if live else "w0"))
            except IdentityError as exc:
                if exc.code != "revoked":
                    raise
            return ("revoked" if before else "already"), True
        except IdentityError:
            return "refuse", False

    def visible(self) -> dict[str, Any]:
        ids = self._listed()
        return {"held": len(ids), "dead": sum(1 for i in ids if self.caller.is_revoked(i))}

    def internals(self) -> dict[str, Any]:
        """What the door and the wallet keep: the revoked set and the listing, by counts."""
        return {
            "revoked": len(self.caller.state.revoked),
            "listed": len(self.scheme.listed),
            "statuses": sorted(info["status"] for info in self.scheme.listed),
            "cache": len(self.caller._cache),
        }

    def close(self) -> None:
        self.loop.close()


class CheckpointDriver:
    """The id allocator, the budget counter and a held result of the kernel, through a checkpoint written as JSON.

    The objects are the kernel's own: the ledger (``RunLedger``), the budget's count (the kernel's ``Accounting`` in a
    state registry) and the holds of the product state. ``snapshot`` writes all three as a session does; ``restore``
    reads them into fresh objects, which is what a restored session runs on. The calls are tool calls, one at a time.
    """

    TOOL = "TOOL_CALL"

    def __init__(self, bound: int = 3) -> None:
        self.bound = bound
        self.saved: dict[str, Any] | None = None
        self.copy: dict[str, Any] = {}
        self._fresh()

    def _fresh(self) -> None:
        from mas.runtime.kernel.state import QProduct, RunLedger
        from mas.runtime.state.accounting import ensure_accounting
        from mas.runtime.state.registry import StateRegistry

        self.q, self.run, self.registry = QProduct(), RunLedger(), StateRegistry()
        self.accounting = ensure_accounting(self.registry)

    def _row(self, cid: int) -> None:
        from mas.runtime.kernel.ledger import RunEvent

        self.run.append(RunEvent(correlation_id=cid, response_kind="TOOL_RESULT", next_step="LLM_CALL", text="r"))

    def _held(self) -> int:
        return next(iter(self.q.holds.by_id), 0)

    def apply(self, inp: str) -> tuple[str, bool]:
        import json

        from mas.runtime.edge.state_serialize import (
            q_product_from_dict,
            q_product_to_dict,
            run_from_dict,
            run_to_dict,
        )
        from mas.runtime.machines.gov import gov_clear_hitl, gov_enter_hitl_pending

        if inp in ("call", "hold"):
            if self._held():
                return "busy", False
            cid = self.run.allocate_correlation_id()
            self.accounting.record(self.TOOL, agent="kit", cid=cid)
            if inp == "call":
                self._row(cid)
                return "ran", True
            parked = {"correlation_id": cid, "response_kind": "TOOL_RESULT", "next_step": "LLM_CALL", "text": "r"}
            gov_enter_hitl_pending(
                self.q, request_id=cid, pending_schedule="NONE", tool_name="t", ingress_return=parked
            )
            return "held", True
        if inp == "resolve":
            held = self._held()
            if not held:
                return "unknown", True
            gov_clear_hitl(self.q, held)
            self._row(held)
            return "committed", True
        if inp == "snapshot":
            wire = {"q": q_product_to_dict(self.q), "run": run_to_dict(self.run), "maps": self.registry.snapshot()}
            self.saved = json.loads(json.dumps(wire))
            self.copy = self._view()
            return "saved", True
        if self.saved is None:
            return "none", False
        self._fresh()
        self.q, self.run = q_product_from_dict(self.saved["q"]), run_from_dict(self.saved["run"])
        self.registry.restore(self.saved["maps"], in_process=False)
        return "restored", True

    def _view(self) -> dict[str, Any]:
        held = self._held()
        parked = bool(held and self.q.holds.by_id[held].ingress_return)
        return {
            "alloc": self.run.allocated_high + 1,
            "rows": max((r.correlation_id for r in self.run.events), default=0),
            "held": held,
            "parked": "yes" if parked else "no",
            "spent": self.accounting.count(self.TOOL),
            "calls": len(self.run.events) + (1 if held else 0),
        }

    def visible(self) -> dict[str, Any]:
        copy = self.copy or {"alloc": 1, "rows": 0, "held": 0, "parked": "no", "spent": 0, "calls": 0}
        return {**self._view(), "snapped": int(self.saved is not None), **{f"s_{k}": v for k, v in copy.items()}}

    def internals(self) -> dict[str, Any]:
        """What the kernel's objects keep beyond the table: the rows, the calls awaited, the ids the budget has seen."""
        return {"events": len(self.run.events), "waits": sorted(self.q.calls.ids()), "seen": len(self.accounting.seen)}

    def close(self) -> None:
        return None
