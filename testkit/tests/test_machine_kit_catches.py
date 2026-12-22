#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine kit is mutation-tested: each deliberately broken real object turns its named invariant red, and the real
code of every machine passes. The tables, the exporter and the graph comparer are tested here too."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from kit_rows import one_row
from mas.library.standard.lib.comm import activation as real_activation
from mas.testkit import certify, machines
from mas.testkit.contracts import design_pattern, dp_model, machine
from mas.testkit.contracts.machine import INVARIANTS, MachineSubject, load_target, run_invariants, subject_for
from mas.testkit.contracts.machine_drivers import (
    ActivationDriver,
    CheckpointDriver,
    DpSchedulerDriver,
    HostFlowDriver,
    TimerInboxDriver,
)
from mas.testkit.machines import activation as activation_table
from mas.testkit.machines import dp_scheduler, export
from mas.testkit.machines.model import Machine, Rule, evaluate

# ---- the real code passes -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", machines.NAMES)
def test_the_real_code_conforms_to_its_table(name: str) -> None:
    cls, name = load_target(name)
    rows = run_invariants(subject_for(cls, name, {}))
    assert [(i, v, d) for i, _, v, d in rows if v != "ok"] == []
    # a machine with no real object or no real-clock event has no row for MC-10 / MC-11: they are outside its contract
    outside = set(INVARIANTS) - {i for i, *_ in rows}
    assert not [i for i, _, v, _ in rows if v == "skip"]
    assert (
        outside
        == {
            "activation": {"MC-10", "MC-11"},
            "checkpoint": {"MC-10", "MC-11", "MC-16"},
            "children": {"MC-10", "MC-11", "MC-16"},
            "dp_batch": {"MC-10", "MC-11", "MC-16"},
            "dp_batch_retry": {"MC-10", "MC-11", "MC-16"},
            "dp_scheduler": {"MC-11", "MC-16"},
            "host_flow": {"MC-10", "MC-11", "MC-16"},
            "timer_inbox": {"MC-10"},
            "wallet": {"MC-10", "MC-11", "MC-16"},
        }[name]
    )
    assert len(rows) + len(outside) == len(INVARIANTS)


@pytest.mark.parametrize("name", machines.NAMES)
def test_every_table_is_total_and_reaches_what_it_says(name: str) -> None:
    m = machines.get(name)
    assert m.problems() == []
    graph = m.reachable()
    assert (
        len(graph.states)
        == {
            "activation": 9,
            "checkpoint": 20,
            "children": 10,
            "dp_batch": 16,
            "dp_batch_retry": 11,
            "dp_scheduler": 21,
            "host_flow": 8,
            "timer_inbox": 4,
            "wallet": 9,
        }[name]
    )


def test_certify_all_covers_the_machines() -> None:
    # certify-all (a job of the workflow) runs the same checks as test_the_real_code_conforms_to_its_table on these
    names = [
        "activation",
        "checkpoint",
        "children",
        "dp_batch",
        "dp_batch_retry",
        "dp_scheduler",
        "host_flow",
        "timer_inbox",
        "wallet",
    ]
    assert certify.registered("machine_conformance") == names
    assert list(machines.NAMES) == certify.registered("machine_conformance")


# ---- mutants ------------------------------------------------------------------------------------------------------


class Slot(ActivationDriver):
    """A correct driver over a subclass of the real slot, so a mutant changes one rule of ``on``."""

    cls = real_activation.Activation

    def __init__(self, bound: int = 2) -> None:
        super().__init__(bound)
        self.slot = self.cls()


def mutant(**rules):
    """An activation slot whose ``on`` is wrapped: ``rules`` maps an event to ``f(real_on, slot, event, limit)``."""

    class Mut(real_activation.Activation):
        def on(self, event, limit=None):
            fn = rules.get(event)
            return fn(super().on, self, event, limit) if fn else super().on(event, limit)

    return type("Driver", (Slot,), {"cls": Mut})


def _answer_forgets(on, slot, event, limit):
    out = on(event, limit)
    slot.slot = real_activation.Slot(slot.slot.turns, slot.slot.open + 1)  # the answer did not count
    return out


def _finish_when_idle(on, slot, event, limit):
    try:
        return on(event, limit)
    except real_activation.Refused:
        return "drain"  # accepts a finish nobody started


class Remembers(real_activation.Activation):
    """Has delegated once: from then on it never says ``begin``, though it shows the same state as a fresh slot."""

    dirty = False

    def on(self, event, limit=None):
        out = super().on(event, limit)
        if event == "delegate":
            self.dirty = True
        return real_activation.COUNT if self.dirty and out == real_activation.BEGIN else out


class CapsTurns(real_activation.Activation):
    """A second turn is never reached: ``start`` is refused when one runs."""

    def on(self, event, limit=None):
        if event == "start" and self.turns:
            raise real_activation.Refused("one turn at a time")
        return super().on(event, limit)


class DirtyStart(Slot):
    def __init__(self) -> None:
        super().__init__()
        self.slot.slot = real_activation.Slot(1, 0)


def _wrong_resume(on, slot, event, limit):
    out = on(event, limit)
    return "resume" if out == "wait" else out


MUTANTS = {
    "MC-01": mutant(answer=_answer_forgets),
    "MC-02": mutant(answer=_wrong_resume),
    "MC-03": mutant(finish=_finish_when_idle),
    "MC-05": type("D", (Slot,), {"cls": Remembers}),
    "MC-06": type("D", (Slot,), {"cls": CapsTurns}),
    "MC-07": DirtyStart,
}


def _subject(driver: type, table: Machine | None = None) -> MachineSubject:
    return MachineSubject(table or machines.get("activation"), "activation", driver)


def verdict(subject: MachineSubject, inv_id: str) -> str:
    row = one_row(run_invariants(subject, [inv_id]))
    return row[2]


def test_the_good_slot_passes() -> None:
    cls, _ = load_target("activation")
    subject = MachineSubject(machines.get("activation"), "activation", Slot, cls=cls)
    assert {r[2] for r in run_invariants(subject)} == {"ok"}


def test_a_subject_that_names_no_class_fails_the_hash_check_and_says_so() -> None:
    row = one_row(run_invariants(_subject(Slot), ["MC-13"]))
    assert row[2] == "fail" and "cls" in row[3]


def test_the_documents_check_fails_when_the_docs_are_not_next_to_the_code(monkeypatch) -> None:
    from mas.testkit.machines import spec

    monkeypatch.setattr(spec, "docs_dir", lambda: None)
    row = one_row(run_invariants(_subject(Slot), ["MC-14"]))
    assert row[2] == "fail" and "checkout" in row[3]


@pytest.mark.parametrize("inv_id", MUTANTS)
def test_mutant_is_caught(inv_id: str) -> None:
    assert verdict(_subject(MUTANTS[inv_id]), inv_id) == "fail"


def test_a_table_with_two_moves_for_one_input_fails_complete_inputs() -> None:
    table = machines.get("activation")
    broken = replace(table, rules=(*table.rules, Rule("start", out="'twice'")))
    assert verdict(_subject(Slot, broken), "MC-04") == "fail"


def test_a_table_with_a_hole_fails_complete_inputs() -> None:
    table = machines.get("activation")
    broken = replace(table, rules=tuple(r for r in table.rules if not (r.input == "answer" and r.guard == "open == 0")))
    assert verdict(_subject(Slot, broken), "MC-04") == "fail"


def test_an_input_that_is_never_fed_fails_complete_inputs() -> None:
    table = machines.get("activation")
    inputs = tuple(replace(i, where="False") if i.name == "answer" else i for i in table.inputs)
    assert verdict(_subject(Slot, replace(table, inputs=inputs)), "MC-04") == "fail"


# ---- the bounds: long walks, hidden state, patterns, the clock, the model, the hash -------------------------------


class FarCounter(real_activation.Activation):
    """Right until six delegations are open, then the answer that closes the seventh says nothing is awaited."""

    def on(self, event, limit=None):
        out = super().on(event, limit)
        return real_activation.RESUME if event == "answer" and self.open == 6 else out


class Journal(real_activation.Activation):
    """Keeps a log of everything it was told, which the table cannot show."""

    def __init__(self):
        super().__init__()
        self.log = []

    def on(self, event, limit=None):
        self.log.append(event)
        return super().on(event, limit)


class Tired(real_activation.Activation):
    """Says nothing different for five events, then the turn that ends does not drain: two inputs after a path."""

    seen = 0

    def on(self, event, limit=None):
        self.seen += 1
        out = super().on(event, limit)
        return real_activation.COUNT if self.seen > 5 and out == real_activation.DRAIN else out


def _long(cls: type) -> MachineSubject:
    return replace(
        _subject(type("D", (Slot,), {"cls": cls})),
        scaled=lambda n: (activation_table.build(n), lambda: _wide(cls, n)()),
    )


def _wide(cls: type, n: int):
    class Wide(Slot):
        def __init__(self) -> None:
            super().__init__(n)
            self.slot = cls()

    return Wide


def test_a_fault_beyond_the_counters_of_the_exhaustive_table_is_caught_by_the_walks() -> None:
    assert verdict(_subject(type("D", (Slot,), {"cls": FarCounter})), "MC-01") == "ok"  # inside the table's bound
    assert verdict(_long(FarCounter), "MC-08") == "fail"
    assert verdict(_long(real_activation.Activation), "MC-08") == "ok"


def test_the_walks_are_the_same_every_time_and_reach_the_far_counters() -> None:
    seen: set = set()

    class Spy(Slot):
        def apply(self, inp):
            out = super().apply(inp)
            seen.add((self.slot.turns, self.slot.open))
            return out

    subject = replace(
        _subject(Spy),
        scaled=lambda n: (
            activation_table.build(n),
            lambda: type("W", (Spy,), {"__init__": lambda self: Slot.__init__(self, n)})(),
        ),
    )
    assert verdict(subject, "MC-08") == "ok"
    first = set(seen)
    seen.clear()
    verdict(subject, "MC-08")
    assert seen == first
    assert max(o for _, o in first) >= machine.LONG_BOUND - 1 and max(t for t, _ in first) >= machine.LONG_BOUND - 1


def test_state_the_table_does_not_show_is_caught() -> None:
    assert verdict(_subject(type("D", (Slot,), {"cls": Journal})), "MC-09") == "fail"
    assert verdict(_subject(type("D", (Slot,), {"cls": Tired})), "MC-09") == "fail"


def test_a_machine_with_one_real_object_and_no_timed_hook_is_outside_those_checks() -> None:
    subject = _subject(Slot)
    assert [verdict(subject, i) for i in ("MC-10", "MC-11")] == ["outside", "outside"]


def test_a_step_taken_without_its_event_is_a_failure() -> None:
    from mas.runtime.machines import spec as engine

    class Hidden(real_activation.Activation):
        """Takes the same steps but keeps them from the listener: a step nobody can see."""

        def on(self, event, limit=None):
            old = engine.set_observer(None)
            try:
                return super().on(event, limit)
            finally:
                engine.set_observer(old)

    assert verdict(_subject(type("D", (Slot,), {"cls": Hidden})), "MC-16") == "fail"
    assert verdict(_subject(Slot), "MC-16") == "ok"


def test_a_machine_whose_real_object_does_not_run_the_engine_is_outside_the_observed_check() -> None:
    class Hand(Slot):
        native = False

    assert verdict(_subject(Hand), "MC-16") == "outside"


def test_a_driver_that_declares_a_timed_hook_is_held_to_it() -> None:
    class Late(Slot):
        def timed(self):
            return ["the clock brought an event the table does not have"]

    assert verdict(_subject(Late), "MC-11") == "fail"


def test_a_pattern_that_breaks_the_table_is_caught_in_the_patterns_check() -> None:
    cls, name = load_target("dp_scheduler")

    class Deaf(DpSchedulerDriver):
        def apply(self, inp):
            return ("none", True) if inp == "user" else super().apply(inp)

    pattern = design_pattern.subject_for(cls, "react", {})
    good = MachineSubject(dp_scheduler.common(), name, lambda: DpSchedulerDriver(pattern, fold_noop=True))
    bad = MachineSubject(dp_scheduler.common(), name, lambda: Deaf(pattern, fold_noop=True))
    base = subject_for(cls, name, {})
    assert verdict(replace(base, siblings=lambda: [("good", good)]), "MC-10") == "ok"
    assert verdict(replace(base, siblings=lambda: [("good", good), ("deaf", bad)]), "MC-10") == "fail"


def test_every_registered_pattern_is_checked_against_a_table() -> None:
    names = [n for n, _ in machine._pattern_subjects()]
    assert {"single_pass", "cot", "state_machine", "deterministic_linear", "moderated_rounds"} <= set(names)
    assert "react" not in names  # the table itself


def test_a_timer_that_fires_after_it_was_replaced_is_caught_by_the_real_clock(monkeypatch) -> None:
    from mas.library.standard.lib.comm.receive_host import ReceiveHost

    real = ReceiveHost._fire_timer

    def forgetful(self, key, token):  # does not look at the token: a replaced timer fires too
        with self._lock:
            self._timers.setdefault(key, (0.0, token))
        return real(self, key, self._timers[key][1])

    subject = MachineSubject(machines.get("timer_inbox"), "timer_inbox", TimerInboxDriver)
    assert verdict(subject, "MC-11") == "ok"
    monkeypatch.setattr(ReceiveHost, "_fire_timer", forgetful)
    assert verdict(subject, "MC-11") == "fail"


def test_a_source_file_the_certificate_does_not_hash_is_caught() -> None:
    from mas.runtime import deprecation

    class Reaches(Slot):
        def visible(self):
            deprecation.reset_deprecation_warnings()  # runs a file of mas.runtime that no kind of the kit hashes
            return super().visible()

    cls, _ = load_target("activation")
    subject = MachineSubject(machines.get("activation"), "activation", Reaches, cls=cls)
    assert verdict(subject, "MC-13") == "fail"
    assert verdict(MachineSubject(machines.get("activation"), "activation", Slot, cls=cls), "MC-13") == "ok"


def test_every_invariant_has_a_mutant() -> None:
    covered = {*MUTANTS, "MC-04", "MC-08", "MC-09", "MC-10", "MC-11", "MC-13", "MC-14", "MC-15", "MC-16", "MC-17"}
    assert covered == set(INVARIANTS)


def test_a_real_object_that_raises_is_a_failure_not_a_crash() -> None:
    class Raises(Slot):
        def apply(self, inp):
            raise RuntimeError("boom")

    assert verdict(_subject(Raises), "MC-01") == "fail"


# the real inbox and the real kernel, broken in one place each


def test_a_timer_that_keeps_the_old_one_when_replaced_is_caught() -> None:
    class Keeps(TimerInboxDriver):
        def apply(self, inp):
            if inp.startswith("arm_") and self._token(inp[4:]) is not None:
                return "kept", True
            return super().apply(inp)

    subject = MachineSubject(machines.get("timer_inbox"), "timer_inbox", Keeps)
    assert verdict(subject, "MC-02") == "fail"


def test_a_timer_cancel_that_does_not_drop_is_caught() -> None:
    class CancelLies(TimerInboxDriver):
        def apply(self, inp):
            if inp.startswith("cancel_"):
                return "cancelled", True  # says so, drops nothing
            return super().apply(inp)

    subject = MachineSubject(machines.get("timer_inbox"), "timer_inbox", CancelLies)
    assert verdict(subject, "MC-01") == "fail"


def test_a_scheduler_that_shows_the_wrong_phase_is_caught() -> None:
    cls, name = load_target("dp_scheduler")
    pattern = design_pattern.subject_for(cls, "react", {})

    class Stuck(DpSchedulerDriver):
        def visible(self):
            seen = super().visible()
            return {**seen, "phase": "CTX_BUILD"} if seen["phase"] == "AWAITING_INGRESS" else seen

    subject = MachineSubject(machines.get("dp_scheduler"), name, lambda: Stuck(pattern))
    assert verdict(subject, "MC-01") == "fail"


# ---- the table is the one source of the scheduler's edges ---------------------------------------------------------

LEGACY_EDGES = {
    ("IDLE", "CTX_BUILD"),
    ("CTX_BUILD", "EGRESS_PENDING"),
    ("EGRESS_PENDING", "AWAITING_INGRESS"),
    ("EGRESS_PENDING", "IDLE"),
    ("AWAITING_INGRESS", "EVALUATING"),
    ("EVALUATING", "EGRESS_PENDING"),
    ("EVALUATING", "IDLE"),
    ("AWAITING_INGRESS", "EGRESS_PENDING"),
    ("AWAITING_INGRESS", "IDLE"),
    ("AWAITING_INGRESS", "CTX_BUILD"),  # a steer in the middle of a turn
}
LEGACY_STEP = {
    ("UserInputReceived", "IDLE"): {"CTX_BUILD"},
    ("OperatorSteerReceived", "IDLE"): {"CTX_BUILD"},
    ("OperatorSteerReceived", "AWAITING_INGRESS"): {"CTX_BUILD"},
    ("CtxAssemblyComplete", "CTX_BUILD"): {"AWAITING_INGRESS", "IDLE"},
    ("EngineIoReturn", "AWAITING_INGRESS"): {"AWAITING_INGRESS", "IDLE"},
    ("HitlResolve", "AWAITING_INGRESS"): {"AWAITING_INGRESS", "IDLE"},
}


def test_dp_model_reads_its_edges_and_steps_from_the_table() -> None:
    assert dp_model.EDGES == LEGACY_EDGES
    assert {k: set(v) for k, v in dp_model.STEP.items()} == LEGACY_STEP
    assert dp_model.RESTING == {"IDLE", "CTX_BUILD", "AWAITING_INGRESS"}
    assert dp_model.PHASES == ("IDLE", "CTX_BUILD", "EGRESS_PENDING", "AWAITING_INGRESS", "EVALUATING")
    assert dp_model.ENDS_ANYWHERE == {"LifecyclePause", "LifecycleResume", "LifecycleAbort"}
    assert dp_model.reaches("AWAITING_INGRESS", "IDLE")
    assert dp_scheduler.edges() == dp_model.EDGES


# ---- the exporter and the graph comparer --------------------------------------------------------------------------


def test_the_exports_are_dot_and_json() -> None:
    assert export.to_dot(machines.get("timer_inbox")).startswith("digraph timer_inbox")
    as_json = export.to_json(machines.get("dp_scheduler"))
    json.dumps(as_json)
    assert {r["input"] for r in as_json["rules"]} == {i.name for i in machines.get("dp_scheduler").inputs}


def test_the_table_exported_is_the_graph_it_is_compared_with() -> None:
    for name in machines.NAMES:
        m = machines.get(name)
        assert export.compare(m, export.graph_json(m)) == []
        assert export.compare(m, export.graph_json(m, 2), 2) == []


def test_a_graph_that_differs_is_reported() -> None:
    m = machines.get("activation")
    graph = export.graph_json(m)
    short = {**graph, "edges": graph["edges"][:-1]}
    assert any("edge only in the table" in d for d in export.compare(m, short))
    extra = {**graph, "states": [*graph["states"], {"turns": 2, "open": 3}]}
    extra["edges"] = [*graph["edges"], {"from": 0, "to": len(graph["states"]), "input": "start", "output": "begin"}]
    diffs = export.compare(m, extra)
    assert any("state only in the graph" in d for d in diffs)
    relabelled = {**graph, "edges": [{**e, "output": "x"} for e in graph["edges"]]}
    assert export.compare(m, relabelled)


def test_an_external_graph_without_labels_is_compared_as_moves() -> None:
    m = machines.get("timer_inbox")
    g = export.graph_json(m)
    plain = {
        "states": g["states"],
        "edges": [{"from": g["states"][e["from"]], "to": g["states"][e["to"]]} for e in g["edges"]],
        "initial": g["states"][0],
    }
    assert export.compare(m, plain) == []
    assert export.compare(m, plain, ignore_loops=True) == []
    moves = [(e["from"], e["to"]) for e in plain["edges"] if e["from"] != e["to"]]
    lone = next(mv for mv in moves if moves.count(mv) == 1)
    plain["edges"] = [e for e in plain["edges"] if (e["from"], e["to"]) != lone]
    assert any("edge only in the table" in d for d in export.compare(m, plain))


def test_a_graph_is_cut_at_the_depth_on_both_sides() -> None:
    m = machines.get("activation")
    assert export.compare(m, export.graph_json(m), 2) == []  # a deeper graph, compared at depth 2
    assert export.compare(m, export.graph_json(m, 2)) != []  # a shorter one is not the whole graph


def test_the_kits_real_graph_is_a_graph_check_graph_reads() -> None:
    cls, name = load_target("activation")
    subject = subject_for(cls, name, {})
    run_invariants(subject, ["MC-01"])
    assert export.compare(subject.machine, machine.real_graph(subject), subject.depth, names=("turns", "open")) == []


def test_the_command_line(tmp_path, capsys) -> None:
    from mas.testkit import validate

    assert validate.main(["export-machine", "timer_inbox", "--format", "json"]) == 0
    assert '"rules"' in capsys.readouterr().out
    m = machines.get("timer_inbox")
    good = tmp_path / "g.json"
    good.write_text(json.dumps(export.graph_json(m)), encoding="utf-8")
    assert validate.main(["check-graph", str(good)]) == 0
    graph = export.graph_json(m)
    graph["edges"].pop()
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(graph), encoding="utf-8")
    assert validate.main(["check-graph", str(bad)]) == 1
    assert "not the table's" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        validate.main(["export-machine", "nope"])


def test_expressions_are_a_safe_subset() -> None:
    assert evaluate("1 if a > 1 and not b else 2", {"a": 2, "b": False}) == 1
    for bad in ("__import__('os')", "a.b", "[1]", "f(1)"):
        with pytest.raises(ValueError):
            evaluate(bad, {"a": 1})


# the human's answers the table has: skip, schedule, terminate, and an answer nobody asked for


def _scheduler_subject() -> MachineSubject:
    cls, name = load_target("dp_scheduler")
    return subject_for(cls, name, {"depth": 6})


def test_a_kernel_that_keeps_the_first_answer_whatever_the_next_one_is_caught(monkeypatch) -> None:
    # Kills: a pause that keeps a skip when a block follows (the stricter answer must win).
    from mas.runtime.kernel import hitl_step

    monkeypatch.setattr(hitl_step, "_strictness", lambda *a, **k: 0)
    assert verdict(_scheduler_subject(), "MC-01") == "fail"


def test_a_skip_that_is_taken_as_an_allow_is_caught() -> None:
    from mas.runtime.machines.gov import gov_first_hold_id
    from mas.runtime.schema.hitl import HitlResolveChoice
    from mas.runtime.schema.ingress import HitlResolve

    cls, name = load_target("dp_scheduler")
    pattern = design_pattern.subject_for(cls, "react", {})

    class SkipIsAllow(DpSchedulerDriver):
        def _event(self, inp):
            if inp == "hitl_skip":
                return HitlResolve(request_id=gov_first_hold_id(self.inst.kernel.q), resolution=HitlResolveChoice.ALLOW)
            return super()._event(inp)

    subject = MachineSubject(machines.get("dp_scheduler"), "dp_scheduler", lambda: SkipIsAllow(pattern), 4)
    assert verdict(subject, "MC-01") == "fail"


def test_an_answer_for_an_unknown_request_that_changes_the_state_is_caught() -> None:
    cls, name = load_target("dp_scheduler")
    pattern = design_pattern.subject_for(cls, "react", {})

    class Answers(DpSchedulerDriver):
        def _event(self, inp):
            if inp == "hitl_unknown":
                return super()._event("hitl_block")  # answers the held call, not a request nobody holds
            return super()._event(inp)

    subject = MachineSubject(machines.get("dp_scheduler"), "dp_scheduler", lambda: Answers(pattern), 4)
    assert verdict(subject, "MC-01") == "fail"


def _batch_subject():
    cls, name = load_target("dp_batch")
    return subject_for(cls, name, {"depth": 6})


def test_a_pause_that_resets_the_queue_of_a_held_batch_is_caught(monkeypatch) -> None:
    # Kills (kernel-invariants#14, #23): a pause that drops the calls queued behind the held one.
    from mas.runtime.kernel import state

    real = state.end_turn

    def forgetful(q, *, keep_holds=False):
        queued = list(q.queued_tools)
        real(q, keep_holds=keep_holds)
        q.assign("queued_tools", [] if queued else q.queued_tools)

    from mas.runtime.kernel import actions, orchestrator

    monkeypatch.setattr(orchestrator, "end_turn", forgetful)
    monkeypatch.setattr(actions, "end_turn", forgetful)  # the steps ``end_turn*`` of kernel.yaml run it from here
    assert verdict(_batch_subject(), "MC-01") == "fail"


def test_a_batch_driver_that_starts_the_queue_only_after_every_call_is_back_is_caught() -> None:
    # Kills (kernel-invariants#14): a table in which a skip waits for the calls before the held one to return.
    from mas.testkit.machines import dp_batch
    from mas.testkit.machines.model import Rule

    table = dp_batch.MACHINE
    rules = []
    for r in table.rules:
        if r.input == "skip" and "c == 'queued'" in r.guard and "c != 'queued'" not in r.guard and "running" in r.guard:
            rules.append(Rule("skip", guard=r.guard + " and a != 'inflight'", set=r.set, out=r.out, spec=r.spec))
            rules.append(
                Rule("skip", guard=r.guard + " and a == 'inflight'", set={"h": "'done'"}, out="'noop'", spec=r.spec)
            )
        else:
            rules.append(r)
    rules = tuple(rules)
    wrong = replace(table, rules=rules)
    cls, name = load_target("dp_batch")
    subject = subject_for(cls, name, {"depth": 6})
    assert verdict(MachineSubject(wrong, name, subject.make, 6), "MC-01") == "fail"


def test_a_table_that_breaks_the_documents_or_its_global_properties_is_caught(monkeypatch) -> None:
    # Kills: MC-14 (a rule cites no row) and MC-15 (an end of turn that leaves a message queued).
    from dataclasses import replace

    table = machines.get("host_flow")
    subject = MachineSubject(table, "host_flow", HostFlowDriver)
    assert verdict(subject, "MC-14") == "ok" and verdict(subject, "MC-15") == "ok"
    uncited = replace(
        table,
        rules=tuple(replace(r, spec=()) for r in table.rules),
        inputs=tuple(replace(i, spec=()) for i in table.inputs),
    )
    assert verdict(MachineSubject(uncited, "host_flow", HostFlowDriver), "MC-14") == "fail"
    leaky = replace(
        table,
        rules=tuple(
            replace(r, set={**r.set, "queued": "queued - 1"}) if r.input == "end" and r.set.get("queued") == "0" else r
            for r in table.rules
        ),
    )
    assert verdict(MachineSubject(leaky, "host_flow", HostFlowDriver), "MC-15") == "fail"


def test_a_retry_that_drops_or_repeats_a_call_of_the_batch_is_caught(monkeypatch) -> None:
    # Kills (kernel-invariants#22): a retried call whose engine call is dropped, or sent again.
    from mas.testkit.contracts.machine_drivers import DpBatchRetryDriver

    cls, name = load_target("dp_batch_retry")
    subject = subject_for(cls, name, {"depth": 6})
    assert verdict(subject, "MC-01") == "ok"

    class Drops(DpBatchRetryDriver):
        def _go(self, event):
            out = super()._go(event)
            self.sent -= 1 if self.sent == 3 else 0  # the retried call's engine call never left
            return out

    class Repeats(DpBatchRetryDriver):
        def _go(self, event):
            out = super()._go(event)
            self.sent += 1 if self.sent == 3 else 0  # the retried call ran again
            return out

    for bad in (Drops, Repeats):
        assert (
            verdict(
                MachineSubject(
                    subject.machine, name, lambda bad=bad: bad(design_pattern.subject_for(cls, "react", {})), 6
                ),
                "MC-01",
            )
            == "fail"
        )


def test_the_specs_are_part_of_what_a_certificate_hashes() -> None:
    """The specs are the machines: a change to one must make every certificate that ran against it stale."""
    from pathlib import Path

    import mas.runtime
    from mas.testkit import certify

    hashed = {p.name for p in certify.tree_of("machines", Path(mas.runtime.__file__).parent)}
    assert {f"{n}.yaml" for n in machines.NAMES} <= hashed
    assert "host.yaml" in hashed  # the coupling too


def test_the_machine_files_a_module_ships_are_hashed_too(tmp_path) -> None:
    """A plugin's ``*.machine.yaml`` (and a package's ``machine.yaml``) is code like a spec: a change to it must make
    the certificate of whatever ran against it stale; other YAML next to the sources is not."""
    from mas.testkit import certify

    for name in ("tasks.py", "task.machine.yaml", "machine.yaml", "library.yaml", "notes.txt"):
        (tmp_path / name).write_text("x")
    assert {p.name for p in certify._tree(tmp_path)} == {"tasks.py", "task.machine.yaml", "machine.yaml"}


def test_a_rule_that_can_never_fire_is_caught() -> None:
    # Kills: MC-17 (a rule no reachable state enables: here a copy of a rule whose guard contradicts itself).
    from dataclasses import replace

    table = machines.get("dp_batch")
    cls, name = load_target("dp_batch")
    real = subject_for(cls, name, {"depth": 6})
    assert table.dead_rules() == [] and verdict(MachineSubject(table, name, real.make, 6), "MC-17") == "ok"
    rule = next(r for r in table.rules if r.input == "a_result")
    dead = replace(rule, guard=f"({rule.guard}) and c == 'inflight' and c == 'queued'")
    wrong = replace(table, rules=(dead, *table.rules))
    assert wrong.dead_rules() == [f"a_result (rule 1): {dead.guard}"]
    assert verdict(MachineSubject(wrong, name, real.make, 6), "MC-17") == "fail"


# ---- the claims of the kernel table (kernel.yaml) ------------------------------------------------------------------


def _kernel_table() -> dict:
    from mas.runtime.kernel import control
    from mas.runtime.spec.yaml_errors import safe_yaml_load

    control.events()  # the classes that carry the rows are imported and known to the compiler
    return safe_yaml_load(control.TABLE_FILE.read_text(encoding="utf-8"))


def _row(data: dict, event: str, **when) -> dict:
    return next(r for r in data["events"][event] if all((r.get("when") or {}).get(k) == v for k, v in when.items()))


def test_the_kernel_table_keeps_its_claims_and_every_claim_cites_a_row_of_the_documents() -> None:
    from mas.runtime.kernel import control
    from mas.testkit.machines import spec as written

    data = _kernel_table()
    assert len(data["claims"]) >= 6 and control._compile(data)
    known = written.rows()
    for name, claim in data["claims"].items():
        assert claim["spec"] and set(claim["spec"]) <= set(known), name


def test_a_retry_that_is_not_bound_to_the_call_that_failed_is_refused() -> None:
    # Kills: the judged retry row without ``bind_tool`` (the call that leaves is not the one that was answered),
    # and the same step before the call is scheduled (it binds nothing).
    from mas.runtime.kernel import control

    for steps in (
        lambda do: [s for s in do if s != "bind_tool"],
        lambda do: ["bind_tool", *[s for s in do if s != "bind_tool"]],
    ):
        data = _kernel_table()
        row = _row(data, "judged", action="retry", op="tool")
        assert "retries" not in row["when"] and row["do"][-1] == "bind_tool"
        row["do"] = steps(row["do"])
        with pytest.raises(ValueError, match="a_retry_is_bound_to_the_call_that_failed"):
            control._compile(data)
    data = _kernel_table()
    rows = [r for r in data["events"]["judged"] if (r.get("when") or {}).get("action") == "retry"]
    rows[-1]["do"] = [*rows[-1]["do"], "bind_tool"]  # a model call bound to a tool
    with pytest.raises(ValueError, match="a_retry_that_is_not_a_tool_call_binds_no_tool"):
        control._compile(data)


def test_a_steer_that_closes_the_turn_it_reaches_is_refused() -> None:
    # Kills: a steer read the other way (a steer in a turn closes the old turn): the row that ends the turn or starts it
    # clean is refused, so the tables, the documents and the tests keep one reading.
    from mas.runtime.kernel import control

    for step in ("end_turn", "reset_turn", "end_turn_keep_holds"):
        data = _kernel_table()
        row = data["events"]["steer"][-1]  # steer.4: a steer in a turn
        assert "when" not in row
        row["do"] = [step, *row.get("do", [])]
        with pytest.raises(ValueError, match="a_steer_in_a_turn_keeps_the_turn"):
            control._compile(data)


def test_a_blacklist_that_covers_the_session_instead_of_the_tool_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Kills: the fact ``listed`` worked out as "any tool is blacklisted" (or for any kind of call), and a table whose
    # blacklisted tool is judged again or whose other calls are skipped.
    from mas.runtime.kernel import control, facts

    assert control._compile(_kernel_table())
    for wrong in (
        lambda blacklist, scheduled, tool: scheduled == "TOOL_CALL" and bool(blacklist),
        lambda blacklist, scheduled, tool: tool in blacklist,
    ):
        monkeypatch.setattr(facts, "listed", wrong)
        with pytest.raises(ValueError, match="a_blacklist_covers_the_tool_not_the_session"):
            control._compile(_kernel_table())
    monkeypatch.undo()
    data = _kernel_table()
    _row(data, "egress", op="tool", listed=True)["do"] = ["claim", "judge"]
    with pytest.raises(ValueError, match="a_blacklisted_tool_is_skipped_without_asking_governance"):
        control._compile(data)
    data = _kernel_table()
    _row(data, "egress", op="tool", listed=True)["when"].pop("op")  # every kind of call is skipped
    with pytest.raises(ValueError, match="a_blacklist_covers_no_other_kind_of_call"):
        control._compile(data)


# ---- what a restore must not lose (checkpoint) ---------------------------------------------------------------------


class _Restore(CheckpointDriver):
    """A kernel whose restore is wrong in one way: ``broken`` names it, the rest is the real one."""

    broken = ""

    def apply(self, inp):
        if inp != "restore" or self.saved is None or not self.broken:
            return super().apply(inp)
        saved = json.loads(json.dumps(self.saved))
        if self.broken == "parked":  # the hold is written without the result parked with it
            for hold in saved["q"]["hitl_holds"].values():
                hold["ingress_return"] = {}
        if self.broken == "ids":  # the allocator is rebuilt from the rows, not from the ids handed out
            saved["run"]["allocated_high"] = max((r["correlation_id"] for r in saved["run"]["events"]), default=0)
        if self.broken == "budget":  # the budget's count is not in the checkpoint
            saved["maps"] = {}
        self.saved, kept = saved, self.saved
        try:
            return super().apply(inp)
        finally:
            self.saved = kept


def _restore_verdict(broken: str) -> str:
    cls, name = load_target("checkpoint")
    make = type("Driver", (_Restore,), {"broken": broken})
    return verdict(MachineSubject(machines.get(name), name, make, 6, cls=cls), "MC-01")


def test_a_restore_that_is_right_passes_and_each_way_it_can_lose_something_is_caught() -> None:
    # Kills: kernel-invariants#47 (the budget count left out of the checkpoint), #48 (the allocator rebuilt from the
    # rows only, which hands out the id of a held call again) and #49 (a hold written without its parked result).
    assert _restore_verdict("") == "ok"
    for broken in ("budget", "ids", "parked"):
        assert _restore_verdict(broken) == "fail", broken


def _checkpoint_with(restore_sets: dict[str, str]) -> Machine:
    table = machines.get("checkpoint")
    rule = next(r for r in table.rules if r.input == "restore" and r.accepted)
    wrong = replace(rule, set={**rule.set, **restore_sets})
    return replace(table, rules=tuple(wrong if r is rule else r for r in table.rules))


@pytest.mark.parametrize(
    ("sets", "property_name"),
    [
        ({"spent": "0", "calls": "s_calls"}, "the_budget_counts_the_calls_the_kernel_knows"),
        ({"alloc": "s_rows + 1"}, "no_id_is_handed_out_twice"),
        ({"parked": "'no'"}, "a_hold_carries_its_result"),
        ({"rows": "0"}, "a_restore_gives_back_the_checkpoint"),
    ],
)
def test_a_table_that_loses_something_on_a_restore_breaks_its_property(sets: dict, property_name: str) -> None:
    from mas.testkit.machines.model import check_properties

    assert check_properties(machines.get("checkpoint")) == []
    broken = check_properties(_checkpoint_with(sets))
    assert any(property_name in line for line in broken), broken


def test_a_step_of_the_checkpoint_table_is_an_event() -> None:
    from mas.runtime.machines import trace

    seen: list[dict] = []
    old = trace.set_trace(True, sink=lambda e: seen.append(e) if e.get("event") == "machine_step" else None)
    try:
        machines.get("checkpoint").run(machines.get("checkpoint").initial(), "snapshot")
    finally:
        trace.set_trace(old if old else None)
    assert [(e["machine"], e["input"], e["out"]) for e in seen] == [("checkpoint", "snapshot", "saved")]
