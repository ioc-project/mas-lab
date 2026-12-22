#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wiring of the machines is checked against them, and a spec brings its machines along (runtime side)."""

from __future__ import annotations

from dataclasses import replace

from mas.runtime.machines.coupling import Coupling, load_coupling
from mas.testkit import machines, verify

TABLES = {n: machines.get(n) for n in machines.NAMES}
HOST = load_coupling("host")


def test_the_declared_ports_match_the_tables() -> None:
    assert HOST.problems(TABLES) == []


def _wired(links=None, external=None) -> Coupling:
    return Coupling(
        "t", HOST.machines, HOST.links if links is None else links, HOST.external if external is None else external
    )


def test_a_link_to_an_output_nobody_says_is_found() -> None:
    bad = _wired(links=(*HOST.links, (("timer_inbox", "nonsense"), ("host_flow", "msg"))))
    assert any("never says 'nonsense'" in p for p in bad.problems(TABLES))


def test_an_input_nobody_drives_is_found() -> None:
    bad = _wired(links=HOST.links[1:])  # host_flow.msg now has no source
    assert any("host_flow.msg" in p and "no machine drives it" in p for p in bad.problems(TABLES))


def test_an_input_declared_both_ways_is_found() -> None:
    bad = _wired(external={**HOST.external, "host_flow": {**HOST.external["host_flow"], "msg": "x"}})
    assert any("both linked and external" in p for p in bad.problems(TABLES))


def test_a_dangling_input_and_a_stale_declaration_are_found() -> None:
    bad = _wired(external={**HOST.external, "activation": {"delegate": "x", "nope": "x"}})
    found = bad.problems(TABLES)
    assert any("activation.answer" in p and "no machine drives it" in p for p in found)
    assert any("activation.nope" in p and "is not an input" in p for p in found)


def test_a_machine_that_breaks_a_rule_fails_the_coupling() -> None:
    from dataclasses import replace

    table = TABLES["host_flow"]
    holed = replace(table, rules=tuple(r for r in table.rules if not (r.input == "end" and r.guard == "queued == 0")))
    assert any("exactly one rule" in p for p in HOST.problems({**TABLES, "host_flow": holed}))


def test_the_network_delivers_in_the_order_of_the_links() -> None:
    net = HOST.network()
    net.feed("host_flow", "arm")
    trace = [(d.machine, d.input, d.out) for d in net.feed("host_flow", "fire")]
    assert trace == [
        ("host_flow", "fire", "begin"),
        ("activation", "start", "begin"),
        ("dp_scheduler", "user", "ask_ctx"),
    ]


def test_one_answer_ends_the_turn_of_the_host_then_of_the_slot() -> None:
    net = HOST.network()
    net.feed("host_flow", "msg")  # a turn begins in the host, the slot and the scheduler
    for inp in ("ctx", "llm_stop"):
        trace = net.feed("dp_scheduler", inp)
    ended = [(d.machine, d.input, d.out) for d in trace if d.input in ("end", "finish")]
    assert ended == [("host_flow", "end", "drain"), ("activation", "finish", "drain")]


def test_a_link_that_loops_is_stopped_not_hung() -> None:
    import pytest

    loop = Coupling("loop", ("host_flow",), ((("host_flow", "queued"), ("host_flow", "msg")),), {})
    net = loop.network()
    net.feed("host_flow", "msg")  # begins: nothing queued yet
    with pytest.raises(RuntimeError, match="deliveries"):
        net.feed("host_flow", "msg")


def test_a_network_state_survives_a_checkpoint() -> None:
    net = HOST.network()
    net.feed("host_flow", "msg")
    saved = net.encode()
    other = HOST.network()
    other.decode(saved)
    assert other.states == net.states


def test_a_spec_brings_the_machines_of_its_plugins() -> None:
    spec = {"design_pattern": {"type": "react"}, "communication": {"receive_api": "inbox"}}
    plugins = [{**e, "state": "certified"} for e in verify.plugins_of(spec)]
    got = verify.machines({"plugins": plugins}, run=False)
    names = {p["name"] for p in got["parts"]}
    assert {"dp_scheduler", "dp_batch"} <= names
    assert got["problems"] == []
    assert {"from": "timer_inbox.message", "to": "host_flow.msg"} in got["links"] or "timer_inbox" not in names


def test_every_external_input_has_one_owner_a_plugin_api_or_the_host() -> None:
    assert HOST.api_problems(TABLES) == []


def test_an_input_nobody_owns_or_a_host_input_a_plugin_could_reach_is_reported(monkeypatch) -> None:
    from mas.runtime.contracts import apis

    monkeypatch.setitem(apis.HOST_ONLY, "the clock", (*apis.HOST_ONLY["the clock"], "timer_inbox.arm_a"))
    assert any("timer_inbox.arm_a" in p and "only the host may feed" in p for p in HOST.api_problems(TABLES))
    monkeypatch.setitem(apis.HOST_ONLY, "the clock", ("host_flow.fire",))
    assert any("timer_inbox.fire_a" in p and "no plugin API drives" in p for p in HOST.api_problems(TABLES))


# ---- a plugin that ships its own machine ----------------------------------------------------------------------------

GOOD = """schema: machine/v1
name: gate
vars:
  door: {domain: ["shut", "open"], init: "shut"}
observe: [door]
inputs:
  push: {}
  pull: {}
rules:
  - {input: push, guard: "door == 'shut'", set: {door: "'open'"}, out: "'opened'"}
  - {input: push, guard: "door == 'open'", out: "'same'"}
  - {input: pull, guard: "door == 'open'", set: {door: "'shut'"}, out: "'closed'"}
  - {input: pull, guard: "door == 'shut'", out: "'same'"}
properties:
  can_shut: {kind: reaches, expr: "door == 'shut'"}
"""


def _plugin(tmp_path, monkeypatch, text: str, name: str = "gate_plugin") -> dict:
    (tmp_path / f"{name}.py").write_text("class Gate: ...\n")
    (tmp_path / f"{name}.machine.yaml").write_text(text)
    monkeypatch.syspath_prepend(str(tmp_path))
    return {"plugins": [{"kind": "design_pattern", "name": "gate", "ref": f"{name}:Gate"}]}


def test_a_plugin_machine_that_keeps_the_rules_is_accepted(tmp_path, monkeypatch) -> None:
    assert verify.shipped_machine_problems(_plugin(tmp_path, monkeypatch, GOOD)) == []


def test_a_plugin_machine_with_a_hole_is_refused(tmp_path, monkeypatch) -> None:
    holed = GOOD.replace("""  - {input: pull, guard: "door == 'shut'", out: "'same'"}\n""", "")
    got = verify.shipped_machine_problems(_plugin(tmp_path, monkeypatch, holed, "holed_plugin"))
    assert got and "exactly one rule" in got[0]


def test_a_plugin_machine_that_breaks_its_own_property_is_refused(tmp_path, monkeypatch) -> None:
    stuck = GOOD.replace("""set: {door: "'shut'"}, out: "'closed'\"""", """out: "'closed'\"""")
    got = verify.shipped_machine_problems(_plugin(tmp_path, monkeypatch, stuck, "stuck_plugin"))
    assert any("can_shut" in p for p in got)


def test_a_plugin_machine_that_is_not_a_machine_is_refused(tmp_path, monkeypatch) -> None:
    got = verify.shipped_machine_problems(
        _plugin(tmp_path, monkeypatch, "schema: machine/v1\nname: x\nzzz: 1\n", "junk_plugin")
    )
    assert got and "unknown keys" in got[0]


def test_check_machine_reads_a_file_and_says_what_breaks(tmp_path, capsys) -> None:
    from mas.testkit import validate

    good = tmp_path / "good.yaml"
    good.write_text(GOOD)
    bad = tmp_path / "bad.yaml"
    bad.write_text(GOOD.replace("'shut'\"}, out: \"'closed'\"", "'open'\"}, out: \"'closed'\""))
    assert validate.main(["check-machine", str(good)]) == 0
    assert validate.main(["check-machine", str(bad)]) == 1
    assert "can_shut" in capsys.readouterr().out


def test_a_mas_composes_machines_by_name_and_a_plugin_machine_by_file(tmp_path) -> None:
    (tmp_path / "gate.machine.yaml").write_text(GOOD)
    (tmp_path / "mas.coupling.yaml").write_text(
        """schema: coupling/v1
name: mine
machines: [gate.machine.yaml, timer_inbox, host_flow, activation, dp_scheduler, dp_batch, dp_batch_retry]
links:
  - {from: "gate.opened", to: "host_flow.msg"}
  - {from: "host_flow.begin", to: "activation.start"}
  - {from: "activation.begin", to: "dp_scheduler.user"}
  - {from: "dp_scheduler.answer", to: "host_flow.end"}
  - {from: "dp_scheduler.answer", to: "activation.finish"}
external:
  gate: {"a person": [push, pull]}
  timer_inbox: {"the clock": [arm_a, cancel_a, fire_a, stale_a, arm_b, cancel_b, fire_b, stale_b]}
  host_flow: {"the clock": [arm, cancel, fire, stale]}
  activation: {"the agent": [delegate, answer]}
  dp_scheduler:
    "the world": [steer, steer_mid, steer_held, ctx, ctx_blocked, ctx_held, ctx_ended, user_fails, llm_stop, llm_tool,
      llm_tool_held, llm_error, tool_result, tool_error, stale, late, hitl_allow, hitl_schedule, hitl_skip,
      hitl_block, hitl_terminate, hitl_unknown, pause, resume, abort]
  dp_batch: {"the world": [a_result, h_result, c_result, allow, skip, block, pause, resume, abort]}
  dp_batch_retry: {"the world": [a_result, b_result, c_result, pause, resume, abort]}
"""
    )
    mine = load_coupling(tmp_path / "mas.coupling.yaml")
    assert mine.problems() == []
    net = mine.network()
    trace = [(d.machine, d.input, d.out) for d in net.feed("gate", "push")]
    assert trace[:3] == [("gate", "push", "opened"), ("host_flow", "msg", "begin"), ("activation", "start", "begin")]
    assert any("gate.pull" in p for p in replace(mine, external={**mine.external, "gate": {"push": "x"}}).problems())


# ---- the layers come from the syncs a machine joins ----------------------------------------------------------------


def test_the_layers_are_derived_from_the_syncs_and_nothing_else() -> None:
    layers = HOST.layers(TABLES)
    assert (layers["timer_inbox"], layers["host_flow"], layers["activation"], layers["dp_scheduler"]) == (1, 2, 3, 4)
    assert layers["dp_batch"] == layers["dp_batch_retry"] == layers["children"] == layers["wallet"] == 1
    assert HOST.problems(TABLES) == []
    assert HOST.needs(TABLES)["dp_scheduler"] == ("activation",)  # it joins activation.begin; the answers are feedback


def test_a_machine_put_in_between_moves_the_ones_above_it() -> None:
    before = HOST.layers(TABLES)
    after = replace(HOST, links=(*HOST.links, (("wallet", "delegated"), ("timer_inbox", "arm_a")))).layers(TABLES)
    for name in ("timer_inbox", "host_flow", "activation", "dp_scheduler"):
        assert after[name] == before[name] + 1
    assert after["wallet"] == before["wallet"] and after["dp_batch"] == before["dp_batch"]


def test_a_loop_of_syncs_with_no_feedback_marked_is_found() -> None:
    bare = replace(HOST, feedback=frozenset())
    assert any("form a loop with no feedback marked" in p for p in bare.problems(TABLES))
    assert "activation" not in bare.layers(TABLES)


def test_a_feedback_that_closes_no_loop_is_found() -> None:
    odd = replace(HOST, feedback=HOST.feedback | {(("timer_inbox", "message"), ("host_flow", "msg"))})
    assert any("closes no loop" in p for p in odd.problems(TABLES))


def test_a_veto_from_a_machine_that_offers_nothing_is_found() -> None:
    bad = replace(HOST, vetoes=((("dp_scheduler", "nothing"), ("wallet", "delegate")),))
    assert any("offers no transition 'nothing'" in p for p in bad.problems(TABLES))


def _gate(extra_links: str = "", rule_out: str = "allow", inputs: str = "  go: {when: 'True'}\n") -> str:
    return (
        "schema: machine/v1\nname: gate\ndoc: a test gate\n"
        f"links:\n{extra_links}"
        "vars: {n: {domain: [a], init: a}}\n"
        f"inputs:\n{inputs}"
        f"rules:\n  - {{input: go, out: \"'{rule_out}'\"}}\n"
    )


_CALL = '  - {from: "dp_scheduler.call", to: "gate.go", role: veto, answers: [allow]}\n'


def test_a_veto_that_names_no_answer_or_no_input_is_found() -> None:
    from mas.runtime.machines import spec

    none = spec.loads(_gate('  - {from: "dp_scheduler.call", to: "gate.go", role: veto, answers: []}\n'))
    assert any("must say which answers" in p for p in none.problems())
    nowhere = spec.loads(_gate('  - {from: "dp_scheduler.call", to: "gate.nope", role: veto, answers: [allow]}\n'))
    assert any("has no input 'nope'" in p for p in nowhere.problems())


def test_a_rule_that_says_more_than_its_veto_allows_is_found() -> None:
    from mas.runtime.machines import spec

    wide = spec.loads(_gate(_CALL, rule_out="block"))
    assert any("says ['block'] but the veto" in p for p in wide.problems())
    assert not any("says" in p and "veto" in p for p in spec.loads(_gate(_CALL)).problems())


def test_a_veto_must_be_written_in_the_file_of_the_machine_that_answers() -> None:
    from mas.runtime.machines import spec

    other = spec.loads(_gate('  - {from: "dp_scheduler.call", to: "other.go", role: veto, answers: [allow]}\n'))
    assert any("written in the file of the machine that answers" in p for p in other.problems())


def test_a_table_that_vetoes_nothing_is_not_a_policy() -> None:
    import pytest
    from mas.runtime.machines import policy, spec

    with pytest.raises(ValueError, match="it vetoes no transition"):
        policy.PolicySet([spec.loads(_gate())])


def test_a_veto_to_an_input_the_machine_lacks_is_found_in_the_coupling() -> None:
    bad = replace(HOST, vetoes=((("dp_scheduler", "call"), ("wallet", "nope")),))
    assert any("wallet has no input 'nope'" in p for p in bad.problems(TABLES))


def test_the_feedback_a_plugin_machine_declares_joins_the_coupling() -> None:
    from mas.runtime.machines import spec

    loop = spec.loads(
        "schema: machine/v1\nname: loopy\ndoc: a test machine\n"
        'links:\n  - {from: "dp_scheduler.answer", to: "loopy.result", feedback: true}\n'
        "vars: {n: {domain: [a], init: a}}\ninputs:\n  result: {}\nrules:\n  - {input: result, out: \"''\"}\n"
    )
    joined = HOST.assemble({"loopy": loop})
    assert (("dp_scheduler", "answer"), ("loopy", "result")) in joined.feedback


def test_the_veto_a_plugin_machine_declares_joins_the_coupling_once() -> None:
    from mas.runtime.machines import spec

    gate = spec.loads(_gate(_CALL))
    joined = HOST.assemble({"gate": gate})
    assert joined.vetoes.count((("dp_scheduler", "call"), ("gate", "go"))) == 1
    again = replace(joined).assemble({"gate": gate})
    assert again.vetoes.count((("dp_scheduler", "call"), ("gate", "go"))) == 1  # assembling twice adds nothing


OWNER = """schema: machine/v1
name: owner
vars: {n: {domain: nat, init: 0}}
observe: [n]
check_bound: 2
external: {"the host": [go]}
offers:
  step: {doc: "a step is about to happen", answers: [allow, block]}
inputs: {go: {}}
rules: [{input: go, out: "'x'"}]
"""

JOINER = """schema: machine/v1
name: joiner
vars: {n: {domain: nat, init: 0}}
observe: [n]
check_bound: 2
links:
  - {from: "owner.step", to: "joiner.ask", role: veto, answers: [allow, hold]}
inputs: {ask: {}}
rules: [{input: ask, out: "'allow'"}]
"""


def _owner_and_joiner(joiner: str = JOINER, owner: str = OWNER) -> Coupling:
    from mas.runtime.machines.spec import loads

    return Coupling("t", (), (), {}).assemble({"owner": loads(owner), "joiner": loads(joiner)})


def test_a_veto_answer_the_owner_does_not_take_is_found() -> None:
    assert any("may answer ['hold']" in p for p in _owner_and_joiner().problems())


def test_a_veto_whose_answers_the_owner_takes_is_clean() -> None:
    fixed = JOINER.replace("answers: [allow, hold]", "answers: [allow, block]")
    assert _owner_and_joiner(fixed).problems() == []


def test_a_veto_shows_among_the_links_of_a_coupling() -> None:
    fixed = JOINER.replace("answers: [allow, hold]", "answers: [allow, block]")
    assert {"from": "owner.step", "to": "joiner.ask", "role": "veto"} in _owner_and_joiner(fixed).links_among(
        ["owner", "joiner"]
    )


def test_a_pool_needs_an_owner_that_conserves_its_counter() -> None:
    from mas.runtime.machines.spec import loads

    pool_owner = OWNER.replace("offers:", 'links: [{from: "owner.x", to: "taker.take", role: pool}]\noffers:')
    taker = (
        JOINER.split("links:")[0]
        + 'external: {"the host": [take]}\ninputs: {take: {}}\nrules: [{input: take, out: "\'ok\'"}]\n'
    )
    taker = taker.replace("name: joiner", "name: taker")
    coupling = Coupling("t", (), (), {}).assemble({"owner": loads(pool_owner), "taker": loads(taker)})
    assert any("states no conservation property" in p for p in coupling.problems())
    conserving = pool_owner.replace(
        "inputs: {go: {}}", "inputs: {go: {}}\nproperties: {fine: {kind: conservation, parts: [n], total: n}}"
    )
    fixed = Coupling("t", (), (), {}).assemble({"owner": loads(conserving), "taker": loads(taker)})
    assert not any("conservation" in p for p in fixed.problems())


def test_a_route_names_an_external_input_and_an_input_that_exists() -> None:
    assert HOST.routes == {("dp_scheduler", "steer"): ("host_flow", "msg")}
    good = replace(HOST, routes={("dp_scheduler", "steer"): ("host_flow", "msg")})
    assert good.problems(TABLES) == []
    bad = replace(
        HOST,
        routes={
            ("dp_scheduler", "user"): ("host_flow", "msg"),  # linked, not external
            ("dp_scheduler", "steer"): ("host_flow", "nope"),
            ("nowhere", "x"): ("host_flow", "msg"),
        },
    )
    found = bad.problems(TABLES)
    assert any("dp_scheduler.user is not an external input" in p for p in found)
    assert any("host_flow has no input 'nope'" in p for p in found)
    assert any("both machines must be in the coupling" in p for p in found)


def test_a_coupling_file_reads_its_routes() -> None:
    from mas.runtime.machines.coupling import from_dict

    data = {"schema": "coupling/v1", "name": "r", "machines": [], "routes": {"a.x": "b.y"}}
    assert from_dict(data).routes == {("a", "x"): ("b", "y")}


def test_a_failed_turn_ends_the_turn_of_the_host_then_of_the_slot() -> None:
    """The scheduler's ``turn_over`` is wired to the end of a turn like its ``answer``: a context the governance blocks
    ends the turn with an ``error`` and no answer, and leaves the host flow and the slot idle."""
    net = HOST.network()
    net.feed("timer_inbox", "arm_a")
    net.feed("timer_inbox", "fire_a")
    assert net.states["host_flow"] == net.tables["host_flow"].decode({"timer": "off", "queued": 0, "slot": "active"})
    trace = net.feed("dp_scheduler", "ctx_blocked")
    assert [(d.machine, d.input) for d in trace] == [
        ("dp_scheduler", "ctx_blocked"),
        ("host_flow", "end"),
        ("activation", "finish"),
    ]
    assert net.encode()["host_flow"]["slot"] == "idle" and net.encode()["activation"]["turns"] == 0


def test_the_environment_rules_say_what_the_outside_may_do() -> None:
    tables = HOST.tables()
    net = HOST.network()
    states = net.states
    assert HOST.allows("dp_scheduler", "steer", states, tables) is True  # an idle steer is a host message: no rule
    assert HOST.allows("dp_scheduler", "resume", states, tables) is False  # nothing was paused
    assert HOST.allows("dp_scheduler", "hitl_allow", states, tables) is False  # no call is held
    assert HOST.allows("dp_scheduler", "pause", states, tables) is True  # no rule: the machine's own where decides
    paused = {
        **states,
        "dp_scheduler": tables["dp_scheduler"].decode({**net.encode()["dp_scheduler"], "ctrl": "paused"}),
    }
    assert HOST.allows("dp_scheduler", "resume", paused, tables) is True


def test_a_rule_over_a_machine_that_is_not_there_has_nothing_to_say() -> None:
    tables = {"dp_scheduler": HOST.tables()["dp_scheduler"]}
    states = {"dp_scheduler": tables["dp_scheduler"].initial()}
    assert HOST.allows("dp_scheduler", "pause", states, tables) is True  # it names host_flow, which is absent


def test_a_bad_environment_rule_is_found() -> None:
    bad = replace(
        HOST,
        environment={
            "nope.x": "True",
            "dp_scheduler.nope": "True",
            "dp_scheduler.steer": "ghost_var == 1",
            "dp_scheduler.resume": "dp_scheduler_ctrl ==",
        },
    )
    found = bad.problems()
    assert any("environment nope.x: not an input" in p for p in found)
    assert any("environment dp_scheduler.nope: not an input" in p for p in found)
    assert any("ghost_var in 'ghost_var == 1' is not a variable" in p for p in found)
    assert any("environment dp_scheduler.resume:" in p for p in found)
    assert HOST.problems() == []


def test_a_coupling_file_reads_its_environment() -> None:
    from mas.runtime.machines.coupling import from_dict

    data = {
        "schema": "coupling/v1",
        "name": "x",
        "machines": [],
        "environment": {"a.b": "a_v == 1"},
    }
    assert from_dict(data).environment == {"a.b": "a_v == 1"}
