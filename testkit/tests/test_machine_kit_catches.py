#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The machine kit is mutation-tested: each deliberately broken real object turns its named invariant red, and the real
code of every machine passes. The tables, the exporter and the graph comparer are tested here too."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from mas.library.standard.lib.comm import activation as real_activation
from mas.testkit import certify, machines
from mas.testkit.contracts import design_pattern, dp_model, machine
from mas.testkit.contracts.machine import INVARIANTS, MachineSubject, load_target, run_invariants, subject_for
from mas.testkit.contracts.machine_drivers import ActivationDriver, DpSchedulerDriver, TimerInboxDriver
from mas.testkit.machines import activation as activation_table
from mas.testkit.machines import dp_scheduler, export
from mas.testkit.machines.model import Machine, Rule, evaluate

# ---- the real code passes -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", machines.NAMES)
def test_the_real_code_conforms_to_its_table(name: str) -> None:
    cls, name = load_target(name)
    rows = run_invariants(subject_for(cls, name, {}))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip")] == []
    skipped = {i for i, _, v, _ in rows if v == "skip"}
    assert skipped == {"activation": {"MC-10", "MC-11"}, "dp_scheduler": {"MC-11"}, "timer_inbox": {"MC-10"}}[name]
    assert len(rows) == len(INVARIANTS)


@pytest.mark.parametrize("name", machines.NAMES)
def test_every_table_is_total_and_reaches_what_it_says(name: str) -> None:
    m = machines.get(name)
    assert m.problems() == []
    graph = m.reachable()
    assert len(graph.states) == {"activation": 9, "dp_scheduler": 13, "timer_inbox": 4}[name]


def test_certify_all_covers_the_machines(tmp_path) -> None:
    assert certify.registered("machine_conformance") == ["activation", "dp_scheduler", "timer_inbox"]
    report = certify.issue_all(["machine_conformance"], out=tmp_path)
    assert [r["plugin"] for r in report["certified"]] == ["activation", "dp_scheduler", "timer_inbox"]
    assert report["failed"] == report["uncertifiable"] == []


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
    (row,) = run_invariants(subject, [inv_id])
    return row[2]


def test_the_good_slot_passes() -> None:
    assert {r[2] for r in run_invariants(_subject(Slot))} <= {"ok", "skip"}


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
    covered = {*MUTANTS, "MC-04", "MC-08", "MC-09", "MC-10", "MC-11", "MC-13"}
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
