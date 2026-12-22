#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``--run-dir`` keeps a standalone run in a folder, as a lab run does: run.json, traces/events.jsonl, result.json.

One decorator gives the flag to ``chat``, ``tui``, ``serve`` and ``run-mas``; each finds the folder the same way.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import click
import pytest
import yaml
from click.testing import CliRunner
from mas.ctl.cli.commands.chat import chat_cmd
from mas.ctl.cli.commands.run_mas import run_mas_cmd
from mas.ctl.cli.commands.serve import serve_agent_cmd
from mas.ctl.cli.commands.tui import tui_cmd
from mas.ctl.cli.obs_flags import resolve_observability_config, run_dir_option
from mas.ctl.run_record import RunFolder, active_run, mas_lab_build, model_data_of_agents, recording
from test_flavour_bind import _desk_files, _simulated, resolve_flavour


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _instance(spec: dict) -> MagicMock:
    from mas.runtime.kernel.config import KernelConfig

    instance = MagicMock()
    instance.kernel.config = KernelConfig(agent_spec=spec)
    return instance


def test_the_folder_holds_what_ran_and_how_it_ended(tmp_path: Path) -> None:
    record = {"data_version": "2026.12.15", "decided_by": "model data"}
    folder = RunFolder(tmp_path / "r1", overrides=[".mas.x=secret", ".agent.y=1"], flavour="prod", seed=7, model="m")
    spec = {"models": [{"id": "main", "model": "m", "model_data": record}]}
    folder.start(manifest=tmp_path / "mas.yaml", overlays=["o.yaml"], prompts=["hi"], instances={"a": _instance(spec)})
    run = _read(tmp_path / "r1" / "run.json")
    assert run["run_id"] == "r1" and run["prompt"] == ["hi"] and run["model_seed"] == 7 and run["model"] == "m"
    assert run["overrides"] == [".mas.x", ".agent.y"]  # the paths only: a value may be a credential
    assert run["model_data"] == {"a": {"main": record}} and run["flavour"] == "prod"
    assert {k: run[k] for k in ("mas_lab_version", "mas_lab_commit")} == mas_lab_build()
    assert run["source_hash"] == run["mas_lab_commit"]  # the clearer name; the old key is its alias

    folder.finish(0)
    assert _read(tmp_path / "r1" / "result.json")["status"] == "ok"
    folder.finish(1)
    result = _read(tmp_path / "r1" / "result.json")
    assert result["status"] == "error" and result["exit_code"] == 1 and result["elapsed_ms"] >= 0


def test_a_run_from_flags_has_no_manifest_and_nothing_unset_is_written(tmp_path: Path) -> None:
    RunFolder(tmp_path / "r").start(instances={"a": SimpleNamespace(kernel=None)})
    run = _read(tmp_path / "r" / "run.json")
    assert "manifest" not in run and "model" not in run and "model_data" not in run and "overrides" not in run


def test_model_data_is_collected_per_agent_and_row() -> None:
    row = {"id": "main", "model": "m", "model_data": {"mode": "explicit"}}
    specs = {"a": {"models": [row, {"model": "bare"}]}, "b": {"models": []}, "c": {}}
    assert model_data_of_agents(specs) == {"a": {"main": {"mode": "explicit"}}}


@pytest.mark.parametrize(
    ("raised", "code", "status"),
    [(None, 0, "ok"), (SystemExit(0), 0, "ok"), (SystemExit(None), 0, "ok"), (SystemExit(3), 3, "error")]
    + [(SystemExit("bad"), 1, "error"), (RuntimeError("x"), 1, "error")],
)
def test_the_result_is_written_with_the_exit_code(tmp_path: Path, raised, code: int, status: str) -> None:
    folder = RunFolder(tmp_path / "r")
    assert active_run() is None
    try:
        with recording(folder):
            assert active_run() is folder
            if raised is not None:
                raise raised
    except (SystemExit, RuntimeError):
        pass
    assert active_run() is None
    result = _read(tmp_path / "r" / "result.json")
    assert (result["exit_code"], result["status"]) == (code, status)


def test_without_a_folder_nothing_is_recorded(tmp_path: Path) -> None:
    from mas.ctl.run_record import record_run_start

    before = set(tmp_path.rglob("*"))
    with recording(None):
        assert active_run() is None
        record_run_start(manifest=tmp_path / "m.yaml")  # no active run: no file
    assert set(tmp_path.rglob("*")) == before


def test_the_events_go_into_the_folder_unless_events_file_says_otherwise(tmp_path: Path) -> None:
    def events(**kw) -> str | None:
        cfg = resolve_observability_config(events_file=kw.get("events_file"))
        return cfg.events_file

    assert events() is None  # no run folder: nothing changes
    with recording(RunFolder(tmp_path / "r")):
        assert events() == str(tmp_path / "r" / "traces" / "events.jsonl")
        assert events(events_file=str(tmp_path / "mine.jsonl")) == str(tmp_path / "mine.jsonl")


def test_the_decorator_opens_the_folder_and_hides_the_flag_from_the_command(tmp_path: Path) -> None:
    seen: dict = {}

    @click.command()
    @click.option("--overrides", multiple=True)
    @click.option("--flavour")
    @click.option("--seed", type=int)
    @run_dir_option
    def cmd(overrides, flavour, seed, **kw) -> None:
        seen.update(kw, folder=active_run())
        raise SystemExit(4)

    out = tmp_path / "out"
    result = CliRunner().invoke(
        cmd, ["--overrides", ".a.b=1", "--flavour", "prod", "--seed", "5", "--run-dir", str(out)]
    )
    assert result.exit_code == 4 and seen["folder"].path == out.resolve() and "run_dir" not in seen
    assert _read(out / "result.json")["exit_code"] == 4
    assert (_read(out / "run.json") if (out / "run.json").exists() else None) is None  # the command never started it
    seen.clear()
    assert CliRunner().invoke(cmd, []).exit_code == 4 and seen["folder"] is None


@pytest.mark.parametrize("command", [chat_cmd, tui_cmd, serve_agent_cmd, run_mas_cmd])
def test_every_command_takes_run_dir_the_same_way(command: click.Command) -> None:
    (option,) = [p for p in command.params if p.name == "run_dir"]
    assert option.opts == ["--run-dir"] and option.default is None


def test_run_mas_keeps_its_run_in_the_folder_and_its_events_under_it(tmp_path: Path) -> None:
    import yaml
    from mas.ctl.executor.run_mas import execute_run_mas

    mas, rows, flavour = _desk_files(tmp_path)
    triage = tmp_path / "triage.yaml"
    doc = yaml.safe_load(triage.read_text(encoding="utf-8"))
    doc["spec"]["models"] = [{"id": "main", "model": "claude-sonnet-4-6"}]
    triage.write_text(yaml.safe_dump(doc), encoding="utf-8")
    folder = RunFolder(tmp_path / "run", seed=3)
    with recording(folder), patch("mas.ctl.session.bootstrap.build_engine", return_value=_simulated()):
        rc = execute_run_mas(
            mas,
            prompt="hello",
            validate=False,
            infra_refs=["standard:openai", str(rows)],
            flavour_spec=resolve_flavour(str(flavour)),
        )
    assert rc == 0
    run = _read(folder.path / "run.json")
    assert run["prompt"] == ["hello"] and run["model_seed"] == 3 and run["manifest"] == str(mas.resolve())
    record = run["model_data"]["triage"]["main"]
    assert record["decided_by"] == "model catalog" and "data_version" in record
    assert folder.events_file.is_file()  # the events go under the folder, not next to the manifest
    assert not (mas.parent / "traces").exists()


def test_run_mas_command_writes_the_exit_code_it_exits_with(tmp_path: Path) -> None:
    mas, _rows, _flavour = _desk_files(tmp_path)
    with patch("mas.ctl.cli.commands.run_mas.execute_run_mas", return_value=3):
        result = CliRunner().invoke(
            run_mas_cmd, [str(mas), "-p", "hi", "--run-dir", str(tmp_path / "out"), "--seed", "5", "--no-validate"]
        )
    assert result.exit_code == 3
    assert _read(tmp_path / "out" / "result.json")["exit_code"] == 3


def _agent(tmp_path: Path) -> Path:
    agent = tmp_path / "agent.yaml"
    agent.write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata:\n  name: solo\nspec:\n  description: test\n"
        "  models:\n    - model: gpt-4o-mini\n",
        encoding="utf-8",
    )
    return agent


@pytest.mark.parametrize("failed", [False, True])
def test_chat_keeps_its_run_in_the_folder(tmp_path: Path, failed: bool) -> None:
    agent = _agent(tmp_path)
    boundary = [MagicMock(code="E_TEST", message="turn failed")] if failed else []
    turn = MagicMock(
        text="ok", awaiting_hitl=False, responses=[], trace=MagicMock(boundary_errors=boundary, client_responses=[])
    )
    out = tmp_path / "run"
    with patch("mas.ctl.cli.commands.chat.instantiate_runtime") as inst:
        inst.return_value = (
            _instance({"models": [{"id": "main", "model": "m", "model_data": {"mode": "explicit"}}]}),
            None,
        )
        with patch("mas.ctl.cli.commands.chat.SessionController") as controller:
            controller.return_value.run_turn.return_value = turn
            with patch("mas.ctl.cli.commands.chat.resolve_hitl_from_manifest", return_value=(None, None)):
                with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                    result = CliRunner().invoke(
                        chat_cmd,
                        [str(agent), "--prompt", "hello", "--no-validate", "-I", "--no-control", "--run-dir", str(out)],
                    )
    assert result.exit_code == (1 if failed else 0), result.output
    assert inst.call_args[0][0].events_file == str(out.resolve() / "traces" / "events.jsonl")
    run = _read(out / "run.json")
    assert run["manifest"] == str(agent.resolve()) and run["prompt"] == ["hello"]
    assert run["model_data"] == {"solo": {"main": {"mode": "explicit"}}}
    assert _read(out / "result.json")["status"] == ("error" if failed else "ok")


def test_chat_without_run_dir_writes_no_folder(tmp_path: Path) -> None:
    agent = _agent(tmp_path)
    turn = MagicMock(
        text="ok", awaiting_hitl=False, responses=[], trace=MagicMock(boundary_errors=[], client_responses=[])
    )
    with patch("mas.ctl.cli.commands.chat.instantiate_runtime") as inst:
        inst.return_value = (MagicMock(kernel=None), None)
        with patch("mas.ctl.cli.commands.chat.SessionController") as controller:
            controller.return_value.run_turn.return_value = turn
            with patch("mas.ctl.cli.commands.chat.resolve_hitl_from_manifest", return_value=(None, None)):
                with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                    CliRunner().invoke(chat_cmd, [str(agent), "-p", "hi", "--no-validate", "-I", "--no-control"])
    assert not any(path.name in {"run.json", "result.json"} for path in tmp_path.rglob("*"))


def test_tui_and_serve_keep_their_run_in_the_folder_too(tmp_path: Path) -> None:
    from test_flavour_bind import _agent_file, _rows_file, _solo

    agent, rows, flavour = _solo(tmp_path)
    spec = {"models": [{"id": "main", "model": "m", "model_data": {"mode": "automatic"}}]}
    out = tmp_path / "tui"
    with patch("mas.ctl.cli.commands.tui.instantiate_runtime", return_value=(_instance(spec), None)) as inst:
        with patch("mas.ctl.cli.commands.tui.setup_observability", return_value=None):
            with patch("mas.ctl.cli.commands.tui.build_curses_controller", return_value=MagicMock()):
                with patch("mas.ctl.cli.commands.tui.run_curses_session"):
                    result = CliRunner().invoke(
                        tui_cmd,
                        [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour), "--run-dir", str(out)],
                    )
    assert result.exit_code == 0, result.output
    assert inst.call_args[0][0].events_file == str(out.resolve() / "traces" / "events.jsonl")
    assert _read(out / "run.json")["model_data"] == {"solo": {"main": {"mode": "automatic"}}}
    assert _read(out / "result.json")["status"] == "ok"

    out = tmp_path / "serve"
    agent, rows = _agent_file(tmp_path, "outage"), _rows_file(tmp_path)
    flavour = tmp_path / "serve-flavour.yaml"
    flavour.write_text(
        "apiVersion: mas/v1\nkind: Flavour\nmetadata: {name: s}\nspec:\n  bind:\n    agents:\n"
        "      outage: {agent_comm: [outage-server], usage: listen}\n",
        encoding="utf-8",
    )
    with patch("mas.ctl.cli.commands.serve.instantiate_runtime", return_value=(_instance(spec), None)) as inst:
        with patch("mas.ctl.cli.commands.serve.setup_observability", return_value=None):
            with patch("mas.ctl.executor.mas_session.open_single_agent_chains", return_value=MagicMock()):
                with patch("mas.ctl.cli.commands.serve.expose_agent", side_effect=SystemExit(5)):
                    result = CliRunner().invoke(
                        serve_agent_cmd,
                        [str(agent), "--infra-ref", str(rows), "--flavour", str(flavour), "--run-dir", str(out)],
                    )
    assert result.exit_code == 5, result.output
    assert inst.call_args[0][0].events_file == str(out.resolve() / "traces" / "events.jsonl")
    assert _read(out / "run.json")["manifest"] == str(agent.resolve())
    assert _read(out / "result.json")["exit_code"] == 5


@pytest.mark.parametrize(
    "flag",
    ["--events", "--no-events", "--events-file", "--events-stderr", "--events-stdout", "--events-format"],
)
def test_the_old_events_flags_are_gone(flag: str) -> None:
    import click
    from mas.ctl.cli.obs_flags import observability_options

    @click.command()
    @observability_options
    def cmd(**kw) -> None: ...

    result = click.testing.CliRunner().invoke(cmd, [flag])
    assert result.exit_code == 2 and "No such option" in result.output


def test_no_events_flag_no_warning() -> None:
    import click
    from mas.ctl.cli.obs_flags import observability_options

    @click.command()
    @observability_options
    def cmd(**kw) -> None:
        pass

    assert "deprecated" not in click.testing.CliRunner().invoke(cmd, []).output


def test_a_run_dir_pattern_gets_a_name_a_date_a_time_and_an_id(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from mas.ctl.run_record import run_dir_from_pattern

    when = datetime(2026, 12, 16, 9, 8, 7, tzinfo=timezone.utc)
    path = run_dir_from_pattern("runs/{date}-{time}-{name}", name="triage", base=tmp_path, now=when)
    assert path == tmp_path / "runs" / "2026-12-16-090807-triage"
    first = run_dir_from_pattern("r/{id}", name="x", base=tmp_path)
    assert first != run_dir_from_pattern("r/{id}", name="x", base=tmp_path) and len(first.name) == 8
    assert run_dir_from_pattern(str(tmp_path / "abs"), name="x", base=Path("/elsewhere")) == tmp_path / "abs"
    with pytest.raises(ValueError, match=r"unknown placeholder \{agent\}.*\{name\}.*\{id\}"):
        run_dir_from_pattern("runs/{agent}", name="x", base=tmp_path)


def _configured(tmp_path: Path, pattern: str, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "config.yaml").write_text(f"mas_ctl:\n  run_dir: {pattern}\n", encoding="utf-8")
    return _agent(tmp_path)


def _chat(agent: Path, *args: str):
    turn = MagicMock(
        text="ok", awaiting_hitl=False, responses=[], trace=MagicMock(boundary_errors=[], client_responses=[])
    )
    with patch("mas.ctl.cli.commands.chat.instantiate_runtime") as inst:
        inst.return_value = (_instance({"models": []}), None)
        with patch("mas.ctl.cli.commands.chat.SessionController") as controller:
            controller.return_value.run_turn.return_value = turn
            with patch("mas.ctl.cli.commands.chat.resolve_hitl_from_manifest", return_value=(None, None)):
                with patch("mas.ctl.cli.commands.chat.setup_observability", return_value=None):
                    result = CliRunner().invoke(
                        chat_cmd, [str(agent), "-p", "hi", "--no-validate", "-I", "--no-control", *args]
                    )
    return result, inst


def test_config_run_dir_gives_every_run_its_own_folder_named_after_the_manifest(tmp_path: Path, monkeypatch) -> None:
    agent = _configured(tmp_path, "runs/{name}-{id}", monkeypatch)
    for _ in range(2):
        result, inst = _chat(agent)
        assert result.exit_code == 0, result.output
    folders = sorted((tmp_path / "runs").iterdir())
    assert len(folders) == 2 and all(f.name.startswith("solo-") for f in folders)  # metadata.name, not the file name
    for folder in folders:
        assert _read(folder / "run.json")["manifest"] == str(agent.resolve())
        assert _read(folder / "result.json")["status"] == "ok"
    assert inst.call_args[0][0].events_file in {str(f / "traces" / "events.jsonl") for f in folders}


def test_run_dir_flag_beats_the_config_and_no_run_dir_turns_it_off(tmp_path: Path, monkeypatch) -> None:
    agent = _configured(tmp_path, "runs/{id}", monkeypatch)
    result, _ = _chat(agent, "--run-dir", str(tmp_path / "mine"))
    assert result.exit_code == 0 and (tmp_path / "mine" / "run.json").is_file()
    assert not (tmp_path / "runs").exists()
    result, _ = _chat(agent, "--no-run-dir")
    assert result.exit_code == 0 and not (tmp_path / "runs").exists()


def test_a_pattern_that_repeats_a_folder_is_refused_not_overwritten(tmp_path: Path, monkeypatch) -> None:
    agent = _configured(tmp_path, "runs/{name}", monkeypatch)
    first, _ = _chat(agent)
    assert first.exit_code == 0
    before = (tmp_path / "runs" / "solo" / "run.json").read_text(encoding="utf-8")
    second, _ = _chat(agent)
    assert second.exit_code != 0 and "already holds a run" in second.output and "{time} or {id}" in second.output
    assert (tmp_path / "runs" / "solo" / "run.json").read_text(encoding="utf-8") == before


def test_the_user_config_is_the_default_and_the_workspace_wins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "xdg" / "mas").mkdir(parents=True)
    (tmp_path / "xdg" / "mas" / "config.yaml").write_text("mas_ctl:\n  run_dir: /tmp/ignored/{id}\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "config.yaml").write_text("mas_ctl:\n  run_dir: here/{id}\n", encoding="utf-8")
    result, _ = _chat(_agent(ws))
    assert result.exit_code == 0 and len(list((ws / "here").iterdir())) == 1  # relative to the config file's folder


def test_an_unknown_placeholder_in_the_config_is_a_clear_error(tmp_path: Path, monkeypatch) -> None:
    agent = _configured(tmp_path, "runs/{agent}", monkeypatch)
    result, _ = _chat(agent)
    assert result.exit_code != 0 and "unknown placeholder {agent}" in result.output


def test_run_mas_takes_the_config_run_dir_and_names_the_folder_after_the_mas(tmp_path: Path, monkeypatch) -> None:
    mas, _rows, _flavour = _desk_files(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "config.yaml").write_text("mas_ctl:\n  run_dir: runs/{name}-{id}\n", encoding="utf-8")
    with patch("mas.ctl.cli.commands.run_mas.execute_run_mas", return_value=0):
        result = CliRunner().invoke(run_mas_cmd, [str(mas), "-p", "hi", "--no-validate"])
    assert result.exit_code == 0, result.output
    (folder,) = (tmp_path / "runs").iterdir()
    name = yaml.safe_load(mas.read_text(encoding="utf-8"))["metadata"]["name"]
    assert folder.name.startswith(f"{name}-") and _read(folder / "result.json")["status"] == "ok"


def test_result_json_says_what_the_sinks_lost_during_the_run(tmp_path: Path) -> None:
    from mas.runtime.driver.obs_sinks import note_sink_losses

    note_sink_losses({"early": {"dropped": 9}})  # before the run: not this run's
    folder = RunFolder(tmp_path / "run")
    note_sink_losses({"native": {"dropped": 3, "failed": 1}, "early": {"dropped": 2}})
    folder.finish(0)
    assert _read(tmp_path / "run" / "result.json")["sink_drops"] == {
        "native": {"dropped": 3, "failed": 1},
        "early": {"dropped": 2},
    }
    quiet = RunFolder(tmp_path / "quiet")
    quiet.finish(0)
    assert "sink_drops" not in _read(tmp_path / "quiet" / "result.json")
