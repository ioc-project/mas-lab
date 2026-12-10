#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""How the real code is fed the inputs of a machine table and read back.

A driver is one fresh real object. ``apply(input)`` gives it the input and returns ``(output, accepted)``;
``visible()`` is what of it the table observes; ``close()`` releases it. The names of the outputs are the table's.
"""

from __future__ import annotations

from typing import Any

from mas.testkit.machines import activation as activation_table


class ActivationDriver:
    """The slot of the activation machine of the standard library (``lib/comm/activation.py``), as the host holds it."""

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
        """Everything the slot object holds: only the counters, nothing of how it got there."""
        return {name: repr(value) for name, value in vars(self.slot).items()}

    def close(self) -> None:
        return None


class TimerInboxDriver:
    """The inbox host of the standard library with its clock in our hand and the messages it would queue recorded.

    ``fire`` is the due notice of the timer armed last; ``stale`` is the one of a timer that was replaced (or a notice
    nobody armed). The delay is far away, so the host's own scheduling never fires in the middle of a check.
    """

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


class _Governance:
    """The egress governance of the kernel under check: it allows, blocks the model call or holds the tool call."""

    mode = "allow"

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:  # noqa: ARG002
        from mas.runtime.kernel.coupling import GovDecision

        if self.mode == "block_llm" and intent.op == "LLM_CALL":
            return GovDecision.BLOCK, "kit", "blocked"
        if self.mode == "hold_tool" and intent.op == "TOOL_CALL":
            return GovDecision.HITL, "kit", "ask a human"
        return GovDecision.ALLOW, "kit", "ok"


class DpSchedulerDriver:
    """The kernel under a design pattern, fed the events of the scheduler table one by one.

    An event that answers a call carries the correlation id of the call the kernel waits on (a made-up one when it
    waits on none), so ``stale`` is a return nobody waits for. The governance double is told what to do with the next
    call by the input (``ctx_blocked`` blocks the model call, ``llm_tool_held`` holds the tool call), then allows again.
    """

    STALE = 999_999
    GOVERNED = {"ctx_blocked": "block_llm", "llm_tool_held": "hold_tool"}

    def __init__(self, subject: Any, *, fold_noop: bool = False) -> None:
        from mas.testkit.contracts import design_pattern_world as world

        self.gov = _Governance()
        self.inst = world.instance(subject, egress_governance_plugin=self.gov, hitl_once_per_turn=True)
        self.turns = 0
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
            "hitl_allow": lambda: human(HitlResolveChoice.ALLOW),
            "hitl_block": lambda: human(HitlResolveChoice.BLOCK),
            "pause": LifecyclePause,
            "resume": LifecycleResume,
            "abort": LifecycleAbort,
        }
        events["steer_mid"] = events["steer"]
        events["ctx_blocked"] = events["ctx"]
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
        return "+".join(out) or "none"

    def apply(self, inp: str) -> tuple[str, bool]:
        event = self._event(inp)
        self.gov.mode = self.GOVERNED.get(inp, "allow")
        try:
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
        from mas.runtime.kernel.state_serialize import q_product_to_dict

        q = q_product_to_dict(self.inst.kernel.q)
        kept = {name: q[name] for name in self.KEPT}
        kept["holds"] = sorted(
            (h["tool_name"], h["pending_schedule"], str((h.get("deferred") or {}).get("resolution", "")))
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
            hold = {"ALLOW": "allowed", "BLOCK": "blocked"}.get(answer, "held")
        return {"phase": q.dp.value, "wait": wait, "hold": hold, "ctrl": str(q.ctrl.value).lower()}

    def close(self) -> None:
        return None
