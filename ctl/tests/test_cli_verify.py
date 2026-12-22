#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl verify`` reads the agents of a manifest and hands their specs to the testkit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner
from mas.ctl.cli.commands import verify as command

AGENT = """\
apiVersion: mas/v1
kind: Agent
metadata:
  name: demo
spec:
  description: demo agent
  models:
    - model: gpt-4o-mini
  design_pattern: react
  system_plugins: [timer]
"""


def test_verify_hands_the_spec_to_the_testkit(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen: dict = {}

    def fake_run(cmd, *, input, **_):  # noqa: A002
        seen["cmd"], seen["payload"] = cmd, json.loads(input)
        return subprocess.CompletedProcess(cmd, 3)

    monkeypatch.setattr(command.subprocess, "run", fake_run)
    result = CliRunner().invoke(command.verify_cmd, [str(manifest), "--run", "--strict", "--json"])
    assert result.exit_code == 3  # the testkit's verdict is the command's
    assert seen["cmd"][-3:] == ["mas.testkit.validate", "verify", "--json"]
    assert seen["payload"]["run"] is True
    assert seen["payload"]["strict"] is True
    spec = seen["payload"]["agents"]["demo"]["spec"]
    assert (spec["design_pattern"]["type"], spec["system_plugins"]) == ("react", ["timer"])


def test_verify_finds_nothing_when_the_pattern_needs_nothing(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT.replace("[timer]", "[]"))
    seen: dict = {}
    monkeypatch.setattr(
        command.subprocess,
        "run",
        lambda cmd, *, input, **_: seen.update(payload=json.loads(input)) or subprocess.CompletedProcess(cmd, 0),  # noqa: A002
    )
    CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert seen["payload"]["agents"]["demo"]["findings"] == []  # react asks for nothing


def test_a_manifest_that_does_not_validate_is_an_error(tmp_path: Path) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT.replace("  description: demo agent\n", ""))
    result = CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert result.exit_code != 0
    assert "description" in result.output


def _record(monkeypatch) -> dict:
    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["input"] = cmd, kwargs.get("input")
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(command.subprocess, "run", fake_run)
    monkeypatch.setattr("mas.runtime.secrets.child_env", lambda *_a, **_k: {})  # no host environment in a unit test
    return seen


def test_verify_plugin_runs_the_checks_of_one_plugin(monkeypatch) -> None:
    seen = _record(monkeypatch)
    result = CliRunner().invoke(
        command.verify_cmd, ["--plugin", "design_pattern", "react", "--details", "--trace", "--only", "DP-1", "--json"]
    )
    assert result.exit_code == 1  # the testkit's verdict
    assert seen["input"] is None
    assert seen["cmd"][-8:] == [
        "mas.testkit.validate",
        "design_pattern",
        "react",
        "--only",
        "DP-1",
        "--trace",
        "--details",
        "--json",
    ]


def test_verify_plugin_with_a_name_alone_checks_every_contract_it_implements(monkeypatch) -> None:
    seen = _record(monkeypatch)
    CliRunner().invoke(
        command.verify_cmd, ["--plugin", "confined", "--params", '{"timeout_s": 1}', "--only", "XS-13", "--details"]
    )
    assert seen["cmd"][-8:] == [
        "mas.testkit.validate",
        "plugin",
        "confined",
        "--only",
        "XS-13",
        "--params",
        '{"timeout_s": 1}',
        "--details",
    ]
    assert "--kind" not in seen["cmd"]


def test_verify_kind_narrows_the_contracts_of_a_plugin(monkeypatch) -> None:
    seen = _record(monkeypatch)
    CliRunner().invoke(command.verify_cmd, ["--plugin", "budget", "--kind", "governance", "--kind", "observability"])
    assert seen["cmd"][-6:] == ["plugin", "budget", "--kind", "governance", "--kind", "observability"]


def test_verify_kind_alone_and_certify_with_a_name_alone_are_refused(monkeypatch) -> None:
    seen = _record(monkeypatch)
    alone = CliRunner().invoke(command.verify_cmd, ["--kind", "governance"])
    assert alone.exit_code == 2 and "--plugin" in alone.output
    certify = CliRunner().invoke(command.verify_cmd, ["--plugin", "budget", "--certify"])
    assert certify.exit_code == 2 and "KIND TARGET" in certify.output
    assert not seen


def test_verify_plugin_trace_dir_goes_to_a_design_pattern(monkeypatch) -> None:
    seen = _record(monkeypatch)
    CliRunner().invoke(command.verify_cmd, ["--plugin", "design_pattern", "react", "--trace-dir", "out"])
    assert seen["cmd"][-2:] == ["--trace", "out"]
    refused = CliRunner().invoke(command.verify_cmd, ["--plugin", "timer", "timer", "--trace-dir", "out"])
    assert refused.exit_code == 2 and "design_pattern" in refused.output


def test_verify_plugin_certify_keeps_a_certificate(monkeypatch) -> None:
    seen = _record(monkeypatch)
    CliRunner().invoke(command.verify_cmd, ["--plugin", "timer", "timer", "--certify", "--params", '{"a": 1}'])
    assert seen["cmd"][-6:] == ["mas.testkit.validate", "certify", "timer", "timer", "--params", '{"a": 1}']


def test_verify_plugin_refuses_the_options_of_a_spec(monkeypatch) -> None:
    seen = _record(monkeypatch)
    result = CliRunner().invoke(command.verify_cmd, ["--plugin", "timer", "timer", "--gaps", "--require", "x"])
    assert result.exit_code == 2 and "--require" in result.output and "--gaps" in result.output
    assert not seen


def test_the_options_of_a_plugin_need_plugin(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen = _record(monkeypatch)
    result = CliRunner().invoke(command.verify_cmd, [str(manifest), "--certify"])
    assert result.exit_code == 2 and "--plugin" in result.output
    assert not seen


def test_a_missing_spec_points_to_plugin(monkeypatch) -> None:
    seen = _record(monkeypatch)
    result = CliRunner().invoke(command.verify_cmd, ["react"])
    assert result.exit_code == 2 and "verify --plugin KIND react" in result.output
    assert not seen


def test_plugin_has_no_validate_command() -> None:
    from mas.ctl.cli.commands import plugin

    assert "validate" not in plugin.plugin_group.commands
    assert "certificates" in plugin.plugin_group.commands


# ---- a real MAS manifest whose peers carry state and name a signing key ---------------------------------------------

BUDGET = (Path(__file__).resolve().parents[2] / "docs" / "examples" / "budget" / "budget.machine.yaml").read_text()
TEAM_MAS = """\
apiVersion: mas/v1
kind: MAS
metadata:
  name: team
spec:
  agency:
    agents:
      - {id: planner, ref: agents/planner.yaml}
      - {id: researcher, ref: agents/researcher.yaml}
"""
TEAM_AGENT = """\
apiVersion: mas/v1
kind: Agent
metadata:
  name: {name}
spec:
  description: {name} of the team
  models:
    - model: gpt-4o-mini
  design_pattern: react
  communication:
    receive_api: {{ref: "{module}:Budget"}}
{peers}"""
PEERS = """\
    peers:
      - id: researcher
        link: {{type: a2a, params: {{carried_state: true}}}}
        signing: {signing}
"""


def _team(tmp_path: Path, monkeypatch, signing: str) -> Path:
    """A MAS of two agents whose plugin ships the budget table: the planner's peer carries it over A2A, signed."""
    monkeypatch.syspath_prepend(str(tmp_path))
    for module in ("cli_planner_budget", "cli_researcher_budget"):
        (tmp_path / f"{module}.py").write_text("class Budget: ...\n")
        (tmp_path / f"{module}.machine.yaml").write_text(BUDGET)
    (tmp_path / "agents").mkdir()
    for name in ("planner", "researcher"):
        peers = PEERS.format(signing=signing) if name == "planner" else ""
        text = TEAM_AGENT.format(name=name, module=f"cli_{name}_budget", peers=peers)
        (tmp_path / "agents" / f"{name}.yaml").write_text(text)
    (tmp_path / "mas.yaml").write_text(TEAM_MAS)
    return tmp_path / "mas.yaml"


def _verify_in_process(monkeypatch, keys=None) -> dict:
    """``mas-ctl verify`` as the CLI runs it, with the testkit's verdict taken in this process (the real command
    starts it in a child that would not see the temporary plugin modules)."""
    from mas.testkit import verify as testkit_verify

    seen: dict = {}

    def fake_run(cmd, *, input, **_):  # noqa: A002
        payload = json.loads(input)
        seen["report"] = testkit_verify.verify(payload["agents"], keys=keys, mas=payload.get("mas", False))
        return subprocess.CompletedProcess(cmd, 0 if seen["report"]["ok"] else 1)

    monkeypatch.setattr(command.subprocess, "run", fake_run)
    monkeypatch.setattr("mas.runtime.secrets.child_env", lambda *_a, **_k: {})
    return seen


def _cs4(report: dict) -> dict:
    (edge,) = report["transport"]["edges"]
    return {r["id"]: r for r in edge["checks"]}["CS-4"]


def test_verify_a_mas_manifest_whose_peers_carry_signed_state(tmp_path: Path, monkeypatch) -> None:
    manifest = _team(tmp_path, monkeypatch, "{required: true, key: planner-signing}")
    seen = _verify_in_process(monkeypatch)
    result = CliRunner().invoke(command.verify_cmd, [str(manifest)])
    report = seen["report"]
    assert result.exit_code == 0 and report["ok"] is True
    (edge,) = report["transport"]["edges"]
    assert edge["edge"] == "planner -> researcher" and edge["link"] == "a2a" and edge["names"] == ["budget.slice"]
    assert {r["id"]: r["state"] for r in edge["checks"]} == {"CS-2": "ok", "CS-4": "ok", "CS-6": "ok", "CS-7": "ok"}
    assert "key reference" in " ".join(report["transport"]["limits"])  # no key store: the key is only named


def test_the_same_manifest_without_a_signing_key_fails_verify(tmp_path: Path, monkeypatch) -> None:
    manifest = _team(tmp_path, monkeypatch, "{required: true}")
    seen = _verify_in_process(monkeypatch)
    result = CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert result.exit_code == 1 and seen["report"]["ok"] is False
    assert _cs4(seen["report"])["state"] == "fail" and "no key is named" in _cs4(seen["report"])["why"]


def test_a_key_store_makes_verify_resolve_the_key_the_manifest_names(tmp_path: Path, monkeypatch) -> None:
    from mas.testkit.mocks.carried_signing import HmacKeyStore

    manifest = _team(tmp_path, monkeypatch, "{required: true, key: planner-signing}")
    seen = _verify_in_process(monkeypatch, keys=HmacKeyStore({"planner-signing": ("k1", b"key")}))
    assert CliRunner().invoke(command.verify_cmd, [str(manifest)]).exit_code == 0
    assert "held by the key store" in _cs4(seen["report"])["why"]
    seen = _verify_in_process(monkeypatch, keys=HmacKeyStore({}))
    assert CliRunner().invoke(command.verify_cmd, [str(manifest)]).exit_code == 1
    assert "cannot be resolved" in _cs4(seen["report"])["why"]


def test_mas_is_off_unless_asked_and_does_not_go_with_plugin(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen = _record(monkeypatch)
    CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert json.loads(seen["input"])["mas"] is False
    CliRunner().invoke(command.verify_cmd, [str(manifest), "--mas"])
    assert json.loads(seen["input"])["mas"] is True
    result = CliRunner().invoke(command.verify_cmd, ["--plugin", "timer", "timer", "--mas"])
    assert result.exit_code == 2 and "--mas" in result.output


def test_verify_mas_checks_the_whole_team_of_a_manifest(tmp_path: Path, monkeypatch) -> None:
    manifest = _team(tmp_path, monkeypatch, "{required: true, key: planner-signing}")
    seen = _verify_in_process(monkeypatch)
    assert CliRunner().invoke(command.verify_cmd, [str(manifest), "--mas"]).exit_code == 0
    rows = {r["id"]: r["state"] for r in seen["report"]["whole_mas"]["rows"]}
    assert rows == {"WM-1": "bounded", "WM-2": "bounded", "WM-3": "bounded", "WM-4": "bounded"}
    agent = (tmp_path / "agents" / "researcher.yaml").read_text()
    (tmp_path / "agents" / "researcher.yaml").write_text(agent + "    peers: [planner]\n")  # a ring of waits
    result = CliRunner().invoke(command.verify_cmd, [str(manifest), "--mas"])
    assert result.exit_code == 1
    rows = {r["id"]: r for r in seen["report"]["whole_mas"]["rows"]}
    assert rows["WM-4"]["state"] == "violated" and "planner -> researcher -> planner" in rows["WM-4"]["why"]


def test_a_runtime_engine_that_requires_the_core_machines_reaches_verify(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "config.yaml").write_text("runtime_refs:\n  - runtime.yaml\n", encoding="utf-8")
    (tmp_path / "runtime.yaml").write_text(
        "apiVersion: infra/v1\nkind: RuntimeEngine\nmetadata:\n  name: core\nspec:\n"
        "  engine:\n    require_core_machines: true\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen: dict = {}
    monkeypatch.setattr(
        command.subprocess,
        "run",
        lambda cmd, *, input, **_: seen.update(payload=json.loads(input)) or subprocess.CompletedProcess(cmd, 0),  # noqa: A002
    )
    CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert seen["payload"]["core_machines"] is True


def test_the_core_machines_are_not_required_unless_the_spec_asks(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen: dict = {}
    monkeypatch.setattr(
        command.subprocess,
        "run",
        lambda cmd, *, input, **_: seen.update(payload=json.loads(input)) or subprocess.CompletedProcess(cmd, 0),  # noqa: A002
    )
    CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert seen["payload"]["core_machines"] is False


def test_require_proofs_reaches_verify_from_the_flag_and_from_the_spec(tmp_path: Path, monkeypatch) -> None:
    manifest = tmp_path / "agent.yaml"
    manifest.write_text(AGENT)
    seen: dict = {}
    monkeypatch.setattr(
        command.subprocess,
        "run",
        lambda cmd, *, input, **_: seen.update(payload=json.loads(input)) or subprocess.CompletedProcess(cmd, 0),  # noqa: A002
    )
    CliRunner().invoke(command.verify_cmd, [str(manifest)])
    assert seen["payload"]["require_proofs"] == "off"
    CliRunner().invoke(command.verify_cmd, [str(manifest), "--require-proofs", "refuse"])
    assert seen["payload"]["require_proofs"] == "refuse"
    assert CliRunner().invoke(command.verify_cmd, [str(manifest), "--require-proofs", "x"]).exit_code == 2
