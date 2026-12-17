#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A ring started by the user's own input: the entry agent's turn ends like any other, so the ring runs.

Offline: the model is a fake that answers for each agent. No tutorial tree is used.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fake_openai import FakeOpenAI, text
from tutorial_support import run_cli

IDS = ["editor", "writer", "checker"]


def _write_ring(folder: Path, bound: str) -> None:
    for agent in IDS:
        (folder / "agents" / agent).mkdir(parents=True)
        (folder / "agents" / agent / "agent.yaml").write_text(
            f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {agent}}}\n"
            f"spec:\n  description: The {agent}.\n  context:\n    role: |\n      You are the {agent}. Answer briefly.\n"
            "  turn_end: {params: {end: {call: send, with: {end: true}}, "
            f"error: {{call: send, with: {{to: user, end: true}}}}, {bound}}}}}\n"
        )
    agents = "\n".join(f"      - {{id: {a}, ref: agents/{a}/agent.yaml}}" for a in IDS)
    (folder / "mas.yaml").write_text(
        f"apiVersion: mas/v1\nkind: MAS\nmetadata: {{name: ring, version: '0.1.0'}}\nintent: {{summary: A ring.}}\n"
        f"spec:\n  agency:\n    agents:\n{agents}\n  topology: {{kind: ring, params: {{directed: true}}}}\n"
    )


def _write_experiment(folder: Path) -> None:
    (folder / "dataset.yaml").write_text(
        "apiVersion: lab/v1\nkind: Dataset\nmetadata: {name: q, version: '1.0'}\n"
        "spec:\n  items:\n  - id: item1\n    inputs: {user: go}\n"
    )
    (folder / "experiment.yaml").write_text(
        "experiment:\n  name: ring\n  default_flavour: local\n  models: {main: gpt-4o-mini}\n"
        "  application: {manifest: ./mas.yaml}\n  scenarios:\n  - id: ring\n"
        "    overlays: {logic: [], control: [], infra: []}\n"
        "  dataset: {path: ./dataset.yaml}\n  run: {n_runs: 1}\n  post: []\n"
    )


def _run(
    folder: Path,
    cmd: tuple[str, ...] = ("mas-ctl", "run-mas", "mas.yaml", "-q", "go"),
    env: dict[str, str] | None = None,
) -> tuple[Any, list[str]]:
    turns: list[str] = []

    def script(body: dict[str, Any]) -> dict[str, Any]:
        system = " ".join(str(m.get("content")) for m in body["messages"] if m["role"] == "system")
        who = re.search(r"You are the (\w+)", system).group(1)  # type: ignore[union-attr]
        turns.append(who)
        return text(f"{who} done")

    with FakeOpenAI(script) as fake:
        done = run_cli(list(cmd), cwd=folder, timeout=120, extra_env={**fake.env(), **(env or {})})
    return done, turns


def test_a_ring_runs_from_the_users_input_and_stops_at_its_bound(tmp_path: Path) -> None:
    _write_ring(tmp_path, "max_turns: 2")
    done, turns = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert turns == IDS * 2  # two turns each: the third arrival at the entry runs no turn
    assert "checker done" in done.stdout  # the last answer goes to the user


def test_a_ring_with_a_wider_bound_goes_round_again(tmp_path: Path) -> None:
    _write_ring(tmp_path, "max_turns: 3")
    done, turns = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert turns == IDS * 3


def test_a_ring_arm_of_a_benchmark_starts_from_the_dataset_input(tmp_path: Path) -> None:
    _write_ring(tmp_path, "max_turns: 2")
    _write_experiment(tmp_path)
    # its own controller: the session's one keeps the secret store of the first workspace it served
    own = Path(tempfile.mkdtemp(prefix="mas-ring-", dir="/tmp"))
    env = {"MAS_CONTROLLER_SOCKET": str(own / "c.sock"), "MAS_CONTROLLER_DIR": str(own)}
    env |= {"MAS_CONTROLLER_PID": str(own / "c.pid"), "MAS_CONTROLLER_LOG": str(own / "daemon.log")}
    try:
        done, turns = _run(
            tmp_path, ("mas-lab", "benchmark", "run", "experiment.yaml", "--allow-non-reproducible"), env
        )
    finally:
        run_cli(["mas-lab", "control", "stop"], extra_env=env)
        shutil.rmtree(own, ignore_errors=True)
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
    assert turns == IDS * 2
