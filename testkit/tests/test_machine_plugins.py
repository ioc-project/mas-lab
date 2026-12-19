#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A plugin adds a machine without a line in any runtime file: the machine file says how it plugs in.

Two plugins stand in for the real ones: an identity-like one (a second way to hold an identity, next to the wallet)
and a journal-like one (writes a line before a call goes out and after its result comes back: the durable-execution
journal). Each ships ``<module>.machine.yaml`` with its own wiring (what it needs is derived from its links), who
feeds its inputs, its links and the plugin kind that brings it. The coupling of the agent is assembled from those
files and the checks of a coupling run on it.
"""

from __future__ import annotations

import pytest
from mas.runtime.machines import spec
from mas.runtime.machines.coupling import load_coupling
from mas.testkit import verify

BADGE = """schema: machine/v1
name: badge
doc: "An identity kept as a badge: issued, shown, or revoked."
external:
  "the identity API": [issue, present, revoke]
brought_by: [badge_scheme]
vars:
  status: {domain: [absent, issued, revoked], init: absent}
observe: [status]
inputs:
  issue: {}
  present: {}
  revoke: {}
rules:
  - {input: issue, guard: "status == 'absent'", set: {status: "'issued'"}, out: "'issued'"}
  - {input: issue, guard: "status != 'absent'", out: "'refuse'", accepted: false}
  - {input: present, guard: "status == 'issued'", out: "'shown'"}
  - {input: present, guard: "status != 'issued'", out: "'refuse'", accepted: false}
  - {input: revoke, guard: "status == 'issued'", set: {status: "'revoked'"}, out: "'revoked'"}
  - {input: revoke, guard: "status != 'issued'", out: "'refuse'", accepted: false}
properties:
  can_be_revoked: {kind: reaches, expr: "status == 'revoked'"}
"""

JOURNAL = """schema: machine/v1
name: journal
doc: "The durable journal: an intent line before a call goes out, a result line before the answer counts."
external:
  "the host": [intent]
  "the journal store": [ack]
links:
  - {from: "dp_scheduler.answer", to: "journal.result"}
brought_by: [journal_writer]
vars:
  line: {domain: [idle, intent_written, intent_acked, result_written], init: idle}
observe: [line]
inputs:
  intent: {}
  ack: {}
  result: {}
rules:
  - {input: intent, guard: "line == 'idle'", set: {line: "'intent_written'"}, out: "'append'"}
  - {input: intent, guard: "line != 'idle'", out: "'busy'", accepted: false}
  - {input: ack, guard: "line == 'intent_written'", set: {line: "'intent_acked'"}, out: "'release'"}
  - {input: ack, guard: "line == 'result_written'", set: {line: "'idle'"}, out: "'done'"}
  - {input: ack, guard: "line == 'idle' or line == 'intent_acked'", out: "'stray'", accepted: false}
  - {input: result, guard: "line == 'intent_acked'", set: {line: "'result_written'"}, out: "'append'"}
  - {input: result, guard: "line != 'intent_acked'", out: "'unjournaled'", accepted: false}
properties:
  line_is_written: {kind: reaches, expr: "line == 'result_written'"}
"""


def _agent(tmp_path, monkeypatch, *plugins: tuple[str, str, str]) -> dict:
    """An agent with the react pattern and one plugin per ``(kind, module, machine file text)``."""
    monkeypatch.syspath_prepend(str(tmp_path))
    out = [
        {"kind": "design_pattern", "name": "react", "ref": None, "state": "certified"},
        {"kind": "receive_api", "name": "inbox", "ref": None, "state": "certified"},
    ]
    for kind, module, text in plugins:
        (tmp_path / f"{module}.py").write_text("class Plugin: ...\n")
        (tmp_path / f"{module}.machine.yaml").write_text(text)
        out.append({"kind": kind, "name": module, "ref": f"{module}:Plugin", "state": "certified"})
    return {"plugins": out}


def test_the_runtime_knows_nothing_of_either_plugin() -> None:
    standard = load_coupling("host")
    assert "badge" not in standard.machines and "journal" not in standard.machines
    assert "badge_scheme" not in standard.of_kind and "journal_writer" not in standard.of_kind


def test_an_identity_like_plugin_adds_its_machine_and_no_runtime_file_changes(tmp_path, monkeypatch) -> None:
    agent = _agent(tmp_path, monkeypatch, ("badge_scheme", "badge_plugin", BADGE))
    got = verify.machines(agent, run=False)
    assert got["problems"] == []
    assert load_coupling("host").assemble({"badge": spec.loads(BADGE)}).machines_for({"badge_scheme"}) == ["badge"]


def test_a_journal_like_plugin_is_wired_to_the_machine_it_needs(tmp_path, monkeypatch) -> None:
    agent = _agent(tmp_path, monkeypatch, ("journal_writer", "journal_plugin", JOURNAL))
    got = verify.machines(agent, run=False)
    assert got["problems"] == []
    assert {"from": "dp_scheduler.answer", "to": "journal.result"} in got["links"]


def test_the_journal_follows_the_scheduler_along_the_assembled_links() -> None:
    journal = spec.loads(JOURNAL).check()
    coupling = load_coupling("host").assemble({"journal": journal})
    assert coupling.problems() == []
    assert coupling.layers()["journal"] == coupling.layers()["dp_scheduler"] + 1
    net = coupling.network()
    for machine, inp in [("journal", "intent"), ("journal", "ack"), ("activation", "start"), ("dp_scheduler", "ctx")]:
        net.feed(machine, inp)
    trace = [(d.machine, d.input, d.out) for d in net.feed("dp_scheduler", "llm_stop")]
    assert ("journal", "result", "append") in trace
    assert net.states["journal"] == journal.decode({"line": "result_written"})


def test_a_plugin_machine_is_checked_like_a_library_one(tmp_path, monkeypatch) -> None:
    # it needs a machine that is not wired: the agent has no design pattern, so the journal has nothing to follow
    no_pattern = {
        "plugins": [{"kind": "journal_writer", "name": "j", "ref": "journal_plugin:Plugin", "state": "certified"}]
    }
    _agent(tmp_path, monkeypatch, ("journal_writer", "journal_plugin", JOURNAL))
    assert any("dp_scheduler" in p for p in verify.machines(no_pattern, run=False)["problems"])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            '  "the host": [intent]\n  "the journal store": [ack]\n',
            '  "the host": [intent, ack]\n  "the journal store": [ack]\n',
        ),
        ('{from: "dp_scheduler.answer", to: "journal.result"}', '{from: "dp_scheduler.answer", to: "journal.nothing"}'),
        ('{from: "dp_scheduler.answer", to: "journal.result"}', '{from: "dp_scheduler.answer", to: "children.run"}'),
    ],
)
def test_a_plugin_machine_that_wires_itself_wrongly_is_refused(change: str, message: str) -> None:
    broken = JOURNAL.replace(change, message)
    with pytest.raises(ValueError, match=r"fed by two sources|no input|written in the file"):
        spec.loads(broken).check()


def test_an_input_nobody_feeds_in_a_plugin_machine_is_reported(tmp_path, monkeypatch) -> None:
    lonely = JOURNAL.replace('  "the journal store": [ack]\n', "")
    agent = _agent(tmp_path, monkeypatch, ("journal_writer", "journal_plugin", lonely))
    assert any(
        "journal.ack" in p and "no machine drives it" in p for p in verify.machines(agent, run=False)["problems"]
    )


GUARD = """schema: machine/v1
name: guard
doc: "A plugin table that vetoes the call and hands its answer back to the scheduler's loop."
external:
  "the host": [tick]
links:
  - {from: "guard.verdict", to: "dp_scheduler.result", feedback: true}
  - {from: "dp_scheduler.call", to: "guard.call", role: veto, answers: [allow, block]}
brought_by: [guard_plugin]
vars:
  seen: {domain: [no, yes], init: no}
observe: [seen]
inputs:
  call: {}
  tick: {}
rules:
  - {input: call, set: {seen: "'yes'"}, out: "'allow'"}
  - {input: tick, out: "'verdict'"}
"""


def test_a_plugin_table_brings_its_vetoes_and_its_feedback_to_the_assembled_coupling() -> None:
    guard = spec.loads(GUARD)
    coupling = load_coupling("host").assemble({"guard": guard})
    assert ((("dp_scheduler", "call")), ("guard", "call")) in coupling.vetoes
    assert (("guard", "verdict"), ("dp_scheduler", "result")) in coupling.feedback
    assert coupling.needs()["guard"] == ("dp_scheduler",)


VETOER = """schema: machine/v1
name: vetoer
doc: "A plugin table that answers before a call leaves."
links:
  - {from: "dp_scheduler.call", to: "vetoer.call", role: veto, answers: [allow, block]}
brought_by: [vetoer_plugin]
vars:
  seen: {domain: [idle, asked], init: idle}
observe: [seen]
inputs:
  call: {}
rules:
  - {input: call, set: {seen: "'asked'"}, out: "'allow'"}
"""


def test_a_plugin_table_that_vetoes_the_scheduler_is_shown_and_checked(tmp_path, monkeypatch) -> None:
    agent = _agent(tmp_path, monkeypatch, ("vetoer_plugin", "vetoer_mod", VETOER))
    got = verify.machines(agent, run=False)
    assert got["problems"] == []
    assert {"from": "dp_scheduler.call", "to": "vetoer.call", "role": "veto"} in got["links"]


def test_a_plugin_table_that_answers_more_than_the_scheduler_takes_is_reported(tmp_path, monkeypatch) -> None:
    wide = VETOER.replace("answers: [allow, block]", "answers: [allow, block, maybe]")
    agent = _agent(tmp_path, monkeypatch, ("vetoer_plugin", "vetoer_mod", wide))
    assert any("maybe" in p for p in verify.machines(agent, run=False)["problems"])


def _team(tmp_path, monkeypatch, receiver: bool = True):
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml").read_text()
    planner = _agent(tmp_path, monkeypatch, ("budget_scheme", "planner_budget", text))
    researcher = _agent(tmp_path, monkeypatch, ("budget_scheme", "researcher_budget", text if receiver else VETOER))
    specs = {"planner": {"communication": {"peers": ["researcher"]}}, "researcher": {"communication": {"peers": []}}}
    return {"planner": planner, "researcher": researcher}, specs


def test_a_team_whose_edge_holds_what_a_table_sends_passes_the_carried_check(tmp_path, monkeypatch) -> None:
    agents, specs = _team(tmp_path, monkeypatch)
    assert verify.carried_problems(agents, specs, {}) == []


def test_an_edge_to_a_peer_with_no_table_for_the_field_is_reported(tmp_path, monkeypatch) -> None:
    agents, specs = _team(tmp_path, monkeypatch, receiver=False)
    assert any("no table of the receiver takes it" in p for p in verify.carried_problems(agents, specs, {}))


def test_an_edge_to_an_agent_that_was_not_given_is_reported_not_skipped(tmp_path, monkeypatch) -> None:
    agents, specs = _team(tmp_path, monkeypatch)
    del agents["researcher"]
    assert any("was not given" in p for p in verify.carried_problems(agents, specs, {}))


def test_an_edge_on_a_link_that_declares_nothing_is_refused(tmp_path, monkeypatch) -> None:
    agents, specs = _team(tmp_path, monkeypatch)
    assert any("does not claim `carries`" in p for p in verify.carried_problems(agents, specs, {"planner": "nonesuch"}))


def test_verify_fails_a_team_with_a_carried_problem_and_says_so(tmp_path, monkeypatch) -> None:
    agents, specs = _team(tmp_path, monkeypatch, receiver=False)
    report = {"agents": {}, "ok": False, "carried": verify.carried_problems(agents, specs, {})}
    assert "carried state problem: edge planner -> researcher" in verify.render(report)
