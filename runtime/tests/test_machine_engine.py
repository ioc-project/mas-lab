#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A machine spec runs as it is written: the engine, the file format, the checkpoint, the checks of a spec."""

from __future__ import annotations

import ast
import inspect
import random
from dataclasses import replace

import pytest
from mas.runtime.machines import spec
from mas.runtime.machines.spec import Property, Rule, check_properties, from_dict, load, loads, step

# What the design document says the activation slot does (docs/design/activation-state.md), one row for each event and
# kind of state, as (turns, open, event, limit) -> (turns, open, output). It is written out here, apart from the spec,
# so a rule of the spec that is changed shows up as a row that no longer holds.
ACTIVATION_ROWS = {
    (0, 0, "start", None): (1, 0, "begin"),
    (0, 1, "start", None): (1, 1, "begin"),
    (1, 0, "start", None): (2, 0, "count"),
    (1, 1, "start", None): (2, 1, "count"),
    (0, 0, "finish", None): (0, 0, "refuse"),
    (1, 0, "finish", None): (0, 0, "drain"),
    (2, 0, "finish", None): (1, 0, "count"),
    (1, 1, "finish", None): (0, 1, "count"),
    (0, 0, "delegate", None): (0, 1, "wait"),
    (1, 0, "delegate", None): (1, 1, "wait"),
    (1, 2, "delegate", 2): (1, 2, "refuse"),
    (1, 1, "delegate", 2): (1, 2, "wait"),
    (1, 0, "answer", None): (1, 0, "refuse"),
    (1, 1, "answer", None): (1, 0, "resume"),
    (1, 2, "answer", None): (1, 1, "wait"),
}


def _run(machine, t: int, o: int, event: str, limit: int | None):
    return step(machine, (t, o), event, limit=limit)


def test_the_activation_spec_says_each_row_of_the_design_document() -> None:
    m = load("activation")
    for (t, o, event, limit), (nt, no, out) in ACTIVATION_ROWS.items():
        assert _run(m, t, o, event, limit) == ((nt, no), out), (t, o, event, limit)


def _mutants():
    """Every rule of the activation spec, changed three ways: its output, its update, its guard."""
    m = load("activation")
    for i, r in enumerate(m.rules):
        yield f"rule {i} ({r.input}) says another output", i, replace(r, out="'zzz'")
        if r.set:
            yield f"rule {i} ({r.input}) forgets its update", i, replace(r, set={})
        if r.guard != "True":
            yield f"rule {i} ({r.input}) never applies", i, replace(r, guard="False")


@pytest.mark.parametrize("label,index,rule", list(_mutants()), ids=lambda x: x if isinstance(x, str) else "")
def test_every_rule_of_the_activation_spec_has_a_mutant_the_rows_catch(label: str, index: int, rule: Rule) -> None:
    m = load("activation")
    mutant = replace(m, rules=tuple(rule if j == index else r for j, r in enumerate(m.rules)))
    caught = False
    for (t, o, event, limit), want in ACTIVATION_ROWS.items():
        try:
            caught |= _run(mutant, t, o, event, limit) != want
        except spec.Refusal:
            caught = True
    assert caught, f"{label}: no row of the design document notices"


# ---- the engine ----------------------------------------------------------------------------------------------------


def test_a_step_is_pure_and_leaves_the_spec_alone() -> None:
    m = load("activation")
    before = (m.rules, m.vars)
    state = (1, 1)
    assert step(m, state, "answer") == ((1, 0), "resume")
    assert state == (1, 1) and (m.rules, m.vars) == before


def test_counters_are_whole_numbers_with_no_upper_bound() -> None:
    m = load("activation")
    state = m.initial()
    for _ in range(10_000):
        state, _ = step(m, state, "start")
    assert state == (10_000, 0)
    assert step(m, state, "delegate", limit=None)[1] == "wait"
    with pytest.raises(ValueError, match="nat"):
        m.reachable()  # a walk of the graph needs a bound; the machine itself does not


def test_a_bound_is_for_the_walk_and_only_the_walk() -> None:
    m = load("activation")
    assert len(m.bounded(2).reachable().states) == 9
    assert len(m.bounded(3).reachable().states) == 16
    assert m.bounded(3).bound == 3 and m.bound is None


def test_a_limit_refuses_the_delegation_past_it_and_none_means_no_limit() -> None:
    m = load("activation")
    assert step(m, (1, 3), "delegate", limit=3) == ((1, 3), "refuse")
    assert step(m, (1, 3), "delegate", limit=4) == ((1, 4), "wait")
    assert step(m, (1, 3), "delegate") == ((1, 4), "wait")
    with pytest.raises(ValueError, match="parameter"):
        step(m, (1, 3), "delegate", bogus=1)


def test_nothing_is_compiled_to_python_text() -> None:
    src = inspect.getsource(spec)
    tree = ast.parse(src)
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not {"exec", "eval", "compile"} & called
    assert "import testkit" not in src and "mas.testkit" not in src.replace("imports nothing of the testkit", "")


def test_an_expression_outside_the_subset_is_refused() -> None:
    for bad in ("__import__('os')", "a.b", "f(1)", "[1]", "lambda: 1", "x[0]"):
        with pytest.raises(ValueError, match="not allowed"):
            spec.parse(bad)


def test_expressions_read_like_python() -> None:
    env = {"n": 3, "s": "a"}
    assert spec.evaluate("n + 1", env) == 4 and spec.evaluate("n - 5", env) == -2 and spec.evaluate("-n", env) == -3
    assert spec.evaluate("s in ('a', 'b')", env) is True and spec.evaluate("s not in ('a', 'b')", env) is False
    assert spec.evaluate("1 < n <= 3", env) is True and spec.evaluate("1 < n < 3", env) is False
    assert spec.evaluate("'y' if n > 2 else 'n'", env) == "y"
    assert spec.evaluate("not (n == 3) or s == 'a'", env) is True


# ---- the checkpoint, from the variables ------------------------------------------------------------------------------


def test_a_checkpoint_is_derived_from_the_variables() -> None:
    m = load("activation")
    assert m.encode((3, 1)) == {"turns": 3, "open": 1}
    assert m.decode({"turns": 3, "open": 1}) == (3, 1)
    for bad, why in (
        ({"turns": 3}, "lacks"),
        ({"turns": 3, "open": 1, "x": 0}, "not variables"),
        ({"turns": -1, "open": 0}, "outside its domain"),
        ({"turns": True, "open": 0}, "outside its domain"),
        ({"turns": 1.5, "open": 0}, "outside its domain"),
    ):
        with pytest.raises(ValueError, match=why):
            m.decode(bad)
    sched = load("dp_scheduler")
    with pytest.raises(ValueError, match="outside its domain"):
        sched.decode({**sched.encode(sched.initial()), "ctrl": "dancing"})


@pytest.mark.parametrize("name", [*spec.NAMES, *spec.shipped()])
def test_every_state_of_every_machine_survives_a_checkpoint(name: str) -> None:
    m = spec.machine_named(name)
    m = m.bounded() if any(v.domain is None for v in m.vars) else m
    for state in m.reachable().states:
        assert m.decode(m.encode(state)) == state


# ---- the checks of a spec --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [*spec.NAMES, *spec.shipped()])
def test_every_machine_is_total_deterministic_and_keeps_its_properties(name: str) -> None:
    m = spec.machine_named(name)
    assert m.problems() == []
    assert check_properties(m) == []


def _tiny(**over):
    data = {
        "schema": "machine/v1",
        "name": "t",
        "vars": {"n": {"domain": "nat", "init": 0}},
        "observe": ["n"],
        "inputs": {"up": {"where": "n < bound"}, "down": {}},
        "rules": [
            {"input": "up", "set": {"n": "n + 1"}, "out": "'ok'"},
            {"input": "down", "guard": "n > 0", "set": {"n": "n - 1"}, "out": "'ok'"},
            {"input": "down", "guard": "n == 0", "accepted": False, "out": "'refuse'"},
        ],
    }
    data.update(over)
    return from_dict(data)


def test_a_small_spec_works_and_a_hole_or_an_overlap_is_found() -> None:
    assert _tiny().problems() == []
    rules = _tiny().rules
    hole = replace(_tiny(), rules=rules[:2])
    assert any("exactly one rule" in p for p in hole.problems())
    overlap = replace(_tiny(), rules=(*rules, Rule("up", out="'twice'")))
    assert any("exactly one rule" in p for p in overlap.problems())


def test_a_spec_that_writes_needs_is_refused_because_needs_are_derived() -> None:
    data = {"schema": "machine/v1", "name": "t", "vars": {"n": {"domain": ["a"], "init": "a"}}, "observe": ["n"]}
    data |= {"inputs": {"go": {}}, "rules": [{"input": "go", "out": "'x'"}], "needs": []}
    with pytest.raises(ValueError, match="needs"):
        from_dict(data)


def test_a_rule_that_leaves_a_domain_is_found() -> None:
    fin = from_dict(
        {
            "schema": "machine/v1",
            "name": "t",
            "vars": {"c": {"domain": ["a", "b"], "init": "a"}},
            "observe": ["c"],
            "inputs": {"go": {}},
            "rules": [{"input": "go", "set": {"c": "'z'"}, "out": "'x'"}],
        }
    )
    assert any("outside its domain" in p for p in fin.problems())


def test_a_nat_that_goes_below_zero_is_found() -> None:
    bad = replace(
        _tiny(), rules=tuple(replace(r, guard="True") if r.input == "down" and r.set else r for r in _tiny().rules)
    )
    assert bad.problems()


def test_a_spec_with_a_wrong_name_or_a_wrong_shape_is_refused() -> None:
    for text, why in (
        ("schema: machine/v2\nname: x", "machine/v1"),
        ("schema: machine/v1\nname: x\nsurprise: 1", "unknown keys"),
        ("[1, 2]", "mapping"),
    ):
        with pytest.raises(ValueError, match=why):
            loads(text)
    with pytest.raises(ValueError, match="neither a variable"):
        _tiny(observe=["ghost"])
    with pytest.raises(ValueError, match="neither a variable"):
        replace(_tiny(), rules=(Rule("up", out="ghost"),))
    with pytest.raises(ValueError, match="neither a variable"):
        replace(_tiny(), rules=(Rule("up", set={"n": "m + 1"}),))  # refused when the machine is built, not when run
    with pytest.raises(ValueError, match="not declared"):
        replace(_tiny(), rules=(Rule("sideways"),))


def test_a_property_that_the_graph_breaks_is_found_with_a_witness() -> None:
    m = _tiny()
    for prop, why in (
        (Property("small", "invariant", "n < 2"), "small fails in"),
        (Property("never_zero_again", "reaches", "n == 7"), "never_zero_again fails from"),
        (Property("up_says_ok", "transition", "out == 'no'", when="input == 'up'"), "up_says_ok fails on up"),
    ):
        found = check_properties(replace(m, properties=(prop,)))
        assert found and why in found[0], found
    assert check_properties(replace(m, properties=(Property("fine", "invariant", "n >= 0"),))) == []
    bad = replace(m, properties=(Property("p", "sometimes", "True"),))
    assert any("kind" in p for p in bad.problems())
    bad = replace(m, properties=(Property("p", "invariant", "ghost > 1"),))
    assert any("not a variable" in p for p in bad.problems())


# ---- long random runs against what the spec says, one rule at a time -----------------------------------------------


def test_the_engine_and_the_one_rule_reading_of_the_spec_agree_over_long_runs() -> None:
    """``run`` takes the first rule that holds; the checker's ``step`` demands that exactly one does."""
    for name in ("host_flow", "timer_inbox", "dp_batch", "dp_scheduler"):
        m = load(name)
        walk = m.bounded() if any(v.domain is None for v in m.vars) else m
        rng = random.Random(11)
        state = walk.initial()
        for _ in range(3000):
            inputs = [i.name for i in walk.inputs if walk.in_scope(state, i.name)]
            inp = rng.choice(inputs)
            move = walk.step(state, inp)
            nxt, out, accepted = walk.run(state, inp)
            assert (nxt, str(out), accepted) == (move.state, move.out, move.accepted)
            state = nxt


def test_every_spec_follows_the_schema_in_docs() -> None:
    import json
    from pathlib import Path

    import yaml

    jsonschema = pytest.importorskip("jsonschema")
    schema_file = next(
        (
            p / "docs/schemas/runtime/machine.schema.yaml"
            for p in Path(__file__).resolve().parents
            if (p / "docs/schemas").is_dir()
        ),
        None,
    )
    if schema_file is None:
        pytest.skip("the docs are not next to the code")
    schema = yaml.safe_load(schema_file.read_text(encoding="utf-8"))
    for path in sorted(spec.SPECS.glob("*.yaml")):
        jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")), schema)
    bad = yaml.safe_load((spec.SPECS / "activation.yaml").read_text(encoding="utf-8"))
    for broken in (
        {**bad, "surprise": 1},
        {**bad, "schema": "machine/v2"},
        {k: v for k, v in bad.items() if k != "rules"},
    ):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(json.loads(json.dumps(broken)), schema)


# ---- resources: conservation, the lock, offers with answers ----------------------------------------------------


def _counter(stop_gives_back: bool = True) -> str:
    stop = "{live: 'live - 1', stopped: 'stopped + 1'}" if stop_gives_back else "{live: 'live - 1'}"
    return f"""schema: machine/v1
name: c
vars: {{live: {{domain: nat, init: 0}}, stopped: {{domain: nat, init: 0}}, spawned: {{domain: nat, init: 0}}}}
observe: [live]
check_bound: 3
inputs: {{spawn: {{}}, stop: {{}}}}
rules:
  - {{input: spawn, guard: 'spawned < 3', set: {{live: 'live + 1', spawned: 'spawned + 1'}}, out: "'ok'"}}
  - {{input: spawn, guard: 'spawned >= 3', out: "'no'", accepted: false}}
  - {{input: stop, guard: 'live > 0', set: {stop}, out: "'ok'"}}
  - {{input: stop, guard: 'live == 0', out: "'no'", accepted: false}}
properties:
  none_lost: {{kind: conservation, parts: [live, stopped], total: spawned}}
"""


def test_a_conservation_property_holds_when_every_unit_is_held_or_spent() -> None:
    assert check_properties(loads(_counter())) == []


def test_a_conservation_property_finds_a_unit_that_is_lost() -> None:
    found = check_properties(loads(_counter(stop_gives_back=False)))
    assert found and "none_lost fails" in found[0]


def test_a_conservation_property_must_say_its_parts_and_its_total() -> None:
    text = _counter().replace("parts: [live, stopped], total: spawned", "parts: [live]")
    with pytest.raises(ValueError, match="parts"):
        loads(text)


def test_the_lock_is_never_held_twice_and_comes_back_free() -> None:
    lock = load("lock")
    assert lock.problems() == [] and check_properties(lock) == []
    state, out, ok = lock.run(lock.initial(), "acquire")
    assert (out, ok) == ("granted", True)
    same, out, ok = lock.run(state, "acquire")
    assert (out, ok, same) == ("busy", False, state)
    state, out, ok = lock.run(state, "release")
    assert (out, ok) == ("released", True)
    assert lock.run(state, "release")[1:] == ("stray", False)


def test_an_offer_may_say_which_answers_it_takes() -> None:
    text = _counter() + "offers:\n  go: {doc: 'x', answers: [allow, block]}\n  plain: 'y'\n"
    offers = {n: a for n, _d, a in loads(text).offers}
    assert offers == {"go": ("allow", "block"), "plain": spec.ANSWERS}
