#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A replay routes as the recorded run did: the models its endpoints reported come back from the run folder, no
endpoint is asked, and the registry built afterwards sends each model where the run sent it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mas.ctl.run_record import RunFolder, recording
from mas.ctl.session.engine_factory import restore_run_routing
from mas.library.standard.lib.llm import discovery
from mas.library.standard.lib.llm.providers import llm_providers_from_manifest
from mas.runtime.registry.route_state import RouteStateMismatch

EAST = "http://east.invalid/v1"
LEAVES = {
    "east": {"api_base": EAST, "allowed": "*", "api_key": {"secret": "k"}},
    "any": {"api_base": "http://any.invalid/v1", "api_key": {"secret": "k"}},
}


@pytest.fixture(autouse=True)
def _clean() -> None:
    discovery.clear_discovered_models()
    yield
    discovery.clear_discovered_models()


def _record_a_run(run: Path, models: list[str]) -> None:
    with recording(RunFolder(run)):
        discovery._record(EAST, models)  # what a scan of the endpoint answered
        discovery.announce_routing()  # the call a refresh ends with


def test_a_replay_restores_what_the_run_discovered_and_builds_the_same_routes(tmp_path: Path) -> None:
    run = tmp_path / "run"
    _record_a_run(run, ["alpha"])

    discovery.clear_discovered_models()  # a new process: nothing is known, and the endpoint now says otherwise
    discovery._record(EAST, ["beta"])
    assert restore_run_routing(run) is True
    assert discovery.discovered_models(EAST) == ["alpha"]  # the run's, restored with no request to any endpoint

    registry = llm_providers_from_manifest({"spec": {}}, llm_proxies=LEAVES)
    east, local = registry.providers()
    assert registry.provider_for("alpha") is east and registry.provider_for("beta") is local


def test_a_table_that_builds_another_version_refuses_the_replay(tmp_path: Path) -> None:
    run = tmp_path / "run"
    _record_a_run(run, ["alpha"])
    result = json.loads((run / "result.json").read_text())
    result["routing"]["route_table_version"] = "0" * 64  # the table of the run was not this one
    (run / "result.json").write_text(json.dumps(result))
    with pytest.raises(RouteStateMismatch, match="priorities changed"):
        restore_run_routing(run)


def test_a_run_that_recorded_no_routing_restores_nothing(tmp_path: Path) -> None:
    with recording(RunFolder(tmp_path / "run")):
        pass
    assert restore_run_routing(tmp_path / "run") is False


def test_two_runs_of_a_process_keep_their_own_states(tmp_path: Path) -> None:
    _record_a_run(tmp_path / "one", ["alpha"])
    _record_a_run(tmp_path / "two", ["beta"])
    one = json.loads((tmp_path / "one" / "result.json").read_text())["routing"]
    two = json.loads((tmp_path / "two" / "result.json").read_text())["routing"]
    assert one["states"] == two["states"] == 1 and one["snapshot_key"] != two["snapshot_key"]


def test_the_chat_command_takes_the_run_to_replay() -> None:
    from mas.ctl.cli.commands.chat import chat_cmd

    assert "replay_run" in {p.name for p in chat_cmd.params}


def test_the_serve_command_takes_the_run_to_replay() -> None:
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    assert "replay_run" in {p.name for p in serve_agent_cmd.params}
