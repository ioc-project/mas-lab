#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The wiring of the machines (a coupling spec) is checked against them, and a spec brings its machines along (runtime side)."""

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
    from mas.runtime.boundary import apis

    monkeypatch.setitem(apis.HOST_ONLY, "the clock", (*apis.HOST_ONLY["the clock"], "timer_inbox.arm_a"))
    assert any("timer_inbox.arm_a" in p and "only the host may feed" in p for p in HOST.api_problems(TABLES))
    monkeypatch.setitem(apis.HOST_ONLY, "the clock", ("host_flow.fire",))
    assert any("timer_inbox.fire_a" in p and "no plugin API drives" in p for p in HOST.api_problems(TABLES))


# ---- a plugin that ships its own machine ----------------------------------------------------------------------------

GOOD = """schema: machine/v1
name: gate
needs: []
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
        _plugin(tmp_path, monkeypatch, "schema: machine/v1\nname: x\nneeds: []\nzzz: 1\n", "junk_plugin")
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
    (tmp_path / "gate.machine.yaml").write_text(GOOD.replace("needs: []", "needs: [host_flow]"))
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


# ---- the layers come from what a machine needs ---------------------------------------------------------------------


def _needing(**needs: tuple[str, ...]) -> dict:
    return {n: replace(t, needs=needs.get(n, t.needs)) for n, t in TABLES.items()}


def test_the_layers_are_derived_from_needs_and_nothing_else() -> None:
    layers = HOST.layers(TABLES)
    assert layers["activation"] == layers["timer_inbox"] == 1
    assert layers["dp_batch"] == 1
    assert layers["dp_batch_retry"] == 2  # a retry is part of the batch
    assert layers["dp_scheduler"] == 3
    assert layers["host_flow"] == 4
    assert HOST.problems(TABLES) == []


def test_a_machine_put_in_between_moves_the_ones_above_it() -> None:
    before = HOST.layers(TABLES)
    tables = _needing(dp_batch=("timer_inbox",))
    after = HOST.layers(tables)
    for name in ("dp_batch", "dp_batch_retry", "dp_scheduler", "host_flow"):
        assert after[name] == before[name] + 1
    assert after["timer_inbox"] == before["timer_inbox"] and after["wallet"] == before["wallet"]


def test_a_need_outside_the_coupling_is_found() -> None:
    bad = HOST.problems(_needing(wallet=("nowhere",)))
    assert any("wallet needs 'nowhere'" in p for p in bad)


def test_needs_that_loop_are_found() -> None:
    tables = _needing(activation=("host_flow",))
    assert any("activation: its needs form a loop" in p for p in HOST.problems(tables))
    assert "activation" not in HOST.layers(tables)


def test_a_link_between_machines_that_do_not_need_each_other_is_found() -> None:
    bad = _wired(links=(*HOST.links, (("wallet", "delegated"), ("children", "spawn"))))
    assert any("neither machine needs the other" in p for p in bad.problems(TABLES))


def test_a_layer_without_a_name_wraps_nothing() -> None:
    from mas.runtime.layers.compose import apply_layer

    engine = object()
    assert apply_layer(engine, {}) is engine
