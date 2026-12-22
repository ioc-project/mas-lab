#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The receive API kit is mutation-tested: each deliberately broken plugin must turn its named invariant red,
and every registered receive API must pass."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.runtime.contracts.receive_api import Decision, Envelope
from mas.testkit.contracts.receive_api import (
    INVARIANTS,
    ReceiveApiConformance,
    ReceiveApiSubject,
    run_invariants,
)


class Fifo:
    """A correct receive API: queue everything, start a turn when idle with mail, read it all."""

    plugin_id = "fifo"
    USES = frozenset(
        {"inbox.enqueue", "inbox.wake", "inbox.refuse"}
    )  # it declines a call into a turn that waits for a call of its own

    def decide(self, env, view, agent):
        if env.intent in ("", "task", "ask"):  # a call: its caller waits for the turn, or is told no
            return Decision("decline", reason="busy waiting") if agent.waiting else Decision("start")
        return Decision("queue")

    def activate(self, view, agent):
        return agent.status == "idle" and view.depth > 0

    def take(self, view):
        return list(view.pending)

    def render(self, batch):
        return "\n".join(e.body for e in batch)


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(ReceiveApiSubject(cls, "fifo"), [inv_id]))[2]


class Raises(Fifo):
    def decide(self, env, view, agent):
        if env.body == "":
            raise ValueError("empty")
        return super().decide(env, view, agent)


class NotADecision(Fifo):
    def decide(self, env, view, agent):
        return "queue"


class QueuesNowhere(Fifo):
    def decide(self, env, view, agent):
        return Decision("queue", at=view.depth + 5)


class DeclinesSilently(Fifo):
    def decide(self, env, view, agent):
        return Decision("decline")


class Flaky(Fifo):
    calls = 0

    def decide(self, env, view, agent):
        Flaky.calls += 1
        return Decision("queue", at="head" if Flaky.calls % 2 else "tail")


class TakesTwice(Fifo):
    def take(self, view):
        return [*view.pending, *view.pending]


class TakesStranger(Fifo):
    def take(self, view):
        return [*view.pending, Envelope("zz", "s", "p", "me", 1.0, "boo")]


class TakesFromNothing(Fifo):
    def take(self, view):
        return [Envelope("zz", "s", "p", "me", 1.0, "boo")] if not view.pending else list(view.pending)


class StartsOnNothing(Fifo):
    def take(self, view):
        return []


class StartsOnEmpty(Fifo):
    def activate(self, view, agent):
        return agent.status == "idle"


class RenderNotText(Fifo):
    def render(self, batch):
        return len(batch)


class RenderDrifts(Fifo):
    n = 0

    def render(self, batch):
        RenderDrifts.n += 1
        return str(RenderDrifts.n)


class Mutates(Fifo):
    def take(self, view):
        taken = list(view.pending)
        object.__setattr__(view, "depth", 99)
        return taken


class Remembers(Fifo):
    n = 0

    def decide(self, env, view, agent):
        self.n += 1
        return Decision("queue", at="head" if self.n > 3 else "tail")


class LosesInRender(Fifo):
    def render(self, batch):
        return batch[0].body if batch else ""


class RepeatsInRender(Fifo):
    def render(self, batch):
        return "\n".join(e.body for e in batch for _ in range(2))


class RendersBackwards(Fifo):
    def render(self, batch):
        return "\n".join(e.body for e in reversed(batch))


class StartsWhileWaiting(Fifo):
    def decide(self, env, view, agent):
        return Decision("start") if agent.waiting else super().decide(env, view, agent)


class HoldsAGrudge(Fifo):
    declined = False

    def decide(self, env, view, agent):
        got = super().decide(env, view, agent)
        if self.declined:
            return Decision("drop")
        self.declined = got.action == "decline"
        return got


class NeverActivates(Fifo):
    def activate(self, view, agent):
        return False

    def take(self, view):
        return []


class StarvesALongQueue(Fifo):
    """Wakes only for a short queue: a queue that grew while the run was paused is never served."""

    def activate(self, view, agent):
        return agent.status == "idle" and 0 < view.depth <= 5


class RefusesNothingButDeclaresIt(Fifo):
    """Declares that it refuses messages and queues every one."""

    def decide(self, env, view, agent):
        return Decision("queue")


class Mail(Fifo):
    """Mail waits for a pull: it declares it starts no turn on a queued message."""

    USES = frozenset({"inbox.enqueue", "inbox.refuse"})

    def activate(self, view, agent):
        return False


class Relays(Fifo):
    """Declares another delivery order and that it refuses nothing."""

    delivery_order = "newest first"
    USES = frozenset({"inbox.enqueue", "inbox.wake"})

    def decide(self, env, view, agent):
        return Decision("queue")

    def render(self, batch):
        return "\n".join(e.body for e in reversed(batch))


MUTANTS = [
    (RefusesNothingButDeclaresIt, "RC-12"),
    (StarvesALongQueue, "RC-14"),
    (LosesInRender, "RC-09"),
    (RepeatsInRender, "RC-09"),
    (RendersBackwards, "RC-10"),
    (StartsWhileWaiting, "RC-11"),
    (HoldsAGrudge, "RC-12"),
    (NeverActivates, "RC-13"),
    (Remembers, "RC-08"),
    (Raises, "RC-01"),
    (NotADecision, "RC-01"),
    (QueuesNowhere, "RC-02"),
    (DeclinesSilently, "RC-02"),
    (Flaky, "RC-03"),
    (TakesTwice, "RC-04"),
    (TakesStranger, "RC-04"),
    (TakesFromNothing, "RC-04"),
    (StartsOnNothing, "RC-05"),
    (StartsOnEmpty, "RC-05"),
    (RenderNotText, "RC-06"),
    (RenderDrifts, "RC-06"),
    (Mutates, "RC-07"),
]


def test_fifo_is_correct() -> None:
    assert {i: verdict(Fifo, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    # RC-15 (the inbox gate) is mutated in test_api_gate_delegation_inbox_state_catches.py
    assert {i for _, i in MUTANTS} | {"RC-15"} == set(INVARIANTS)


def test_a_plugin_is_held_only_to_what_it_declares() -> None:
    assert verdict(Mail, "RC-13") == "outside"
    assert verdict(Mail, "RC-12") == "ok"
    assert verdict(Relays, "RC-10") == "outside"
    assert verdict(Relays, "RC-12") == "outside"
    assert verdict(Relays, "RC-13") != "outside"


class TestFifoConformance(ReceiveApiConformance):
    plugin_class = Fifo
