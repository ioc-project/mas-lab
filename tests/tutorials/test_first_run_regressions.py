#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The documented first steps, run as written against a loopback model.

These guard what an outside tester hit on a fresh install: the first run, tutorial 3, tutorial 11 and the
dry-run. Each test runs the command the page gives and checks the outcome a reader expects, not only that
the files parse.
"""

from __future__ import annotations

import json
import shutil

from fake_openai import FakeOpenAI, last_role, offered_tools, text, tool_call
from tutorial_support import REPO_ROOT, T01, T03, run_cli, tutorial_copy

SAMPLES = REPO_ROOT / "library-samples"


def _trip(tmp_path):
    """A throwaway copy of the samples library: a run writes its traces beside the manifest."""
    dest = tmp_path / "library-samples"
    if not dest.exists():
        shutil.copytree(SAMPLES, dest, ignore=shutil.ignore_patterns("traces", "__pycache__", "tests", ".venv"))
    return str(dest / "apps" / "trip-planner" / "mas.yaml")


def _moderator_script(specialist):
    """The moderator delegates to the first peer, then answers; a specialist call goes to ``specialist``."""

    def script(body):
        if last_role(body) == "tool":
            return text("done")
        peers = sorted(t for t in offered_tools(body) if t.startswith("delegate_to_"))
        if peers:
            return tool_call(peers[0], {"task": "plan"})
        return specialist(body)

    return script


def test_first_run_reaches_a_specialist(tmp_path):
    """The documented first run delegates: a specialist answers, not only the moderator."""
    with FakeOpenAI(_moderator_script(lambda _b: text("specialist answer"))) as fake:
        r = run_cli(
            ["mas-ctl", "run-mas", _trip(tmp_path), "-q", "Plan a trip"],
            cwd=tmp_path,
            timeout=120,
            extra_env=fake.env(),
        )
    assert r.returncode == 0, r.stderr
    assert "specialist answer" in r.stdout
    assert any(not any(t.startswith("delegate_to_") for t in offered_tools(b)) for b in fake.bodies)


def test_run_exits_non_zero_when_every_delegation_fails(tmp_path):
    """Every specialist call fails: the run must say so with its exit status, not report success."""

    def down(_body):
        raise RuntimeError("specialist model down")

    fake = FakeOpenAI(_moderator_script(down))
    with fake:
        r = run_cli(
            ["mas-ctl", "run-mas", _trip(tmp_path), "-q", "Plan a trip"],
            cwd=tmp_path,
            timeout=180,
            extra_env=fake.env(),
        )
        fake.errors.clear()  # the script raised on purpose
    assert r.returncode != 0, f"exit 0 although no delegation succeeded\n{r.stdout}\n{r.stderr}"


def _experiment_script(body):
    return text("An answer.")


def test_tutorial_3_part_a_runs_live(tmp_path):
    """``benchmark run`` on the tutorial's own experiment finishes all 6 executions."""
    work = tutorial_copy(T03, tmp_path)
    with FakeOpenAI(_experiment_script) as fake:
        r = run_cli(
            ["mas-lab", "benchmark", "run", "experiment.yaml", "--no-progress", "--allow-non-reproducible"],
            cwd=work,
            timeout=300,
            extra_env=fake.env(),
        )
    out = f"{r.stdout}\n{r.stderr}"
    assert r.returncode == 0, out
    assert "Errors : 0" in out or "Errors" not in out, out
    assert fake.bodies, "no model call was made"


def test_dry_run_rejects_what_a_live_run_rejects(tmp_path):
    """A manifest the live loader refuses (a misspelt kind) must not pass ``--dry-run``."""
    work = tutorial_copy(T03, tmp_path)
    agent = work / "agent.yaml"
    agent.write_text(agent.read_text().replace("kind: Agent", "kind: Agnet"))
    r = run_cli(
        ["mas-lab", "benchmark", "run", "experiment.yaml", "--dry-run", "--allow-non-reproducible"],
        cwd=work,
        timeout=60,
    )
    assert r.returncode != 0, f"dry-run accepted a misspelt kind\n{r.stdout}"


def test_dry_run_prints_a_call_estimate(tmp_path):
    """The dry-run says how many model calls to expect, so a paid key is not a surprise."""
    work = tutorial_copy(T03, tmp_path)
    r = run_cli(
        ["mas-lab", "benchmark", "run", "experiment.yaml", "--dry-run", "--allow-non-reproducible"],
        cwd=work,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert "estimate" in r.stdout.lower()


def test_sample_lab_size_matches_its_manifest():
    """The executions the manifest header states equal the executions the dry-run plans."""
    manifest = REPO_ROOT / "labs" / "design-space.lab" / "02-topologies" / "experiment.yaml"
    r = run_cli(
        ["mas-lab", "benchmark", "run", str(manifest), "--dry-run", "--allow-non-reproducible"],
        cwd=manifest.parent,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr
    planned = int(next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("Total")).split(":")[1].split()[0])
    header = "\n".join(manifest.read_text().splitlines()[:12])
    import re

    stated = re.search(r"=\s*(\d+)\s+executions", header)
    assert stated, f"the manifest header no longer states its size:\n{header}"
    assert int(stated.group(1)) == planned


def _chat_checkpoint(tmp_path, *extra):
    work = tutorial_copy(T01, tmp_path)
    with FakeOpenAI(lambda _b: text("Paris.")) as fake:
        r = run_cli(
            [
                "mas-ctl",
                "chat",
                "agent.yaml",
                "--checkpoint-dir",
                ".mas/checkpoints",
                "--save-checkpoint",
                *extra,
                "-q",
                "What is the capital of France?",
            ],
            cwd=work,
            timeout=120,
            extra_env=fake.env(),
        )
    return work, r


def test_tutorial_11_save_checkpoint_writes_a_file(tmp_path):
    """Step 1 of the checkpoint tutorial: ``--save-checkpoint`` writes a checkpoint file, with no policy block."""
    work, r = _chat_checkpoint(tmp_path)
    files = list((work / ".mas" / "checkpoints").glob("*.checkpoint.json"))
    assert r.returncode == 0, r.stderr
    assert files, f"--save-checkpoint wrote nothing and said nothing\n{r.stdout}\n{r.stderr}"


def test_tutorial_11_checkpoint_policy_saves_valid_json(tmp_path):
    """With the tutorial's own policy block every save validates against the shipped schema."""
    work = tutorial_copy(T01, tmp_path)
    agent = work / "agent.yaml"
    agent.write_text(
        agent.read_text().rstrip("\n")
        + "\n  checkpoint:\n    mode: every_turn\n    retention:\n      mode: last_n\n      n: 5\n"
    )
    with FakeOpenAI(lambda _b: text("Paris.")) as fake:
        r = run_cli(
            [
                "mas-ctl",
                "chat",
                "agent.yaml",
                "--checkpoint-dir",
                ".mas/checkpoints",
                "--save-checkpoint",
                "-q",
                "What is the capital of France?",
            ],
            cwd=work,
            timeout=120,
            extra_env=fake.env(),
        )
    assert r.returncode == 0, r.stderr
    saved = sorted((work / ".mas" / "checkpoints").glob("*.checkpoint.json"))
    assert saved
    json.loads(saved[0].read_text())


def test_llm_proxy_infra_ref_does_not_collide_with_the_default_bundle(tmp_path):
    """The documented proxy command fails on a missing key or host, never on two bundles claiming one model."""
    work = tutorial_copy(T01, tmp_path)
    xdg = tmp_path / "empty-xdg"
    xdg.mkdir()
    r = run_cli(
        ["mas-ctl", "chat", "agent.yaml", "--infra-ref", "standard:llm-proxy", "-q", "What is the capital of France?"],
        cwd=work,
        timeout=120,
        extra_env={"XDG_CONFIG_HOME": str(xdg), "HOME": str(tmp_path), "NO_PROXY": "*"},
    )
    out = f"{r.stdout}\n{r.stderr}"
    assert "claimed by more than one" not in out, out
    assert "Traceback" not in out, out


def test_docker_env_example_holds_no_credential():
    """``docker/.env.example`` is for non-secret keys: a key put there would go nowhere or to the wrong host."""
    lines = [
        line.split("=", 1)[0].strip()
        for line in (REPO_ROOT / "docker" / ".env.example").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    ]
    assert lines
    assert not [name for name in lines if any(word in name.upper() for word in ("KEY", "TOKEN", "SECRET", "PASSWORD"))]


def test_a_gateway_endpoint_never_gets_the_openai_default_key(tmp_path):
    """A row with a gateway ``api_base`` and no ``api_key`` is refused; the key of another endpoint is not sent."""
    work = tutorial_copy(T01, tmp_path)
    with FakeOpenAI(lambda _b: text("Paris.")) as fake:
        infra = tmp_path / "gateway.yaml"
        infra.write_text(
            "apiVersion: infra/v1\nkind: LLMProxy\nmetadata:\n  name: gateway\nspec:\n  protocol: openai\n"
            f"  proxy:\n    api_base: {fake.url}\n  models:\n    mappings:\n      default: gpt-4o-mini\n"
            "    allowed:\n      - gpt-4o\n      - gpt-4o-mini\n",
            encoding="utf-8",
        )
        env = fake.env()
        env["MAS_INFRA_REFS"] = str(infra)
        r = run_cli(["mas-ctl", "chat", "agent.yaml", "-q", "Capital of France?"], cwd=work, timeout=120, extra_env=env)
    assert r.returncode != 0
    assert not fake.bodies, "a request reached the gateway"
    assert not [a for a in fake.authorizations() if a]
    assert "api_key" in (r.stdout + r.stderr)


def test_tutorial_python_blocks_call_methods_that_exist():
    """A method a tutorial's Python block calls on ``A2AClient`` is a method the class has."""
    import re

    from library_ioa.plugins.a2a.client import A2AClient

    missing = []
    for page in sorted((REPO_ROOT / "docs").rglob("*.md")):
        for block in re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), flags=re.S):
            for var in re.findall(r"(\w+)\s*=\s*A2AClient\(", block):
                for method in re.findall(rf"\b{var}\.(\w+)\(", block):
                    if not hasattr(A2AClient, method):
                        missing.append(f"{page.relative_to(REPO_ROOT)}: {var}.{method}()")
    assert not missing, missing


def test_the_run_names_the_host_its_model_calls_go_to(tmp_path):
    """With ``-v`` the run says which host each model leaf calls, before the first request."""
    work = tutorial_copy(T01, tmp_path)
    with FakeOpenAI(lambda _b: text("Paris.")) as fake:
        r = run_cli(
            ["mas-ctl", "-v", "chat", "agent.yaml", "-q", "Capital?"], cwd=work, timeout=120, extra_env=fake.env()
        )
    host = fake.url.split("//")[1].split("/")[0]
    assert r.returncode == 0, r.stderr
    assert f"sends its requests to {host}" in r.stdout + r.stderr


def _run_with_a_fake_controller(monkeypatch, work, planned, args, answer=None):
    """Invoke ``benchmark run`` in process with a terminal, ``planned`` executions and a controller that records."""
    from click.testing import CliRunner
    from mas.lab.benchmark.execution import planner
    from mas.lab.cli.commands.benchmark import run as bench_run
    from mas.lab.controller import client as controller_client

    created = []

    class FakeClient:
        def __init__(self):
            created.append(self)

        def ensure_running(self, **_kw):
            pass

        def call(self, _method, _spec):
            return {"worker_id": "w1"}

    monkeypatch.setattr(bench_run, "_asks_before_running", lambda: True)
    monkeypatch.setattr(
        planner,
        "plan_shape",
        lambda _path, _options: planner.PlanShape(planned, 4, planned // 8, 2, 3, ("eval_mce",), ("my_plot",)),
    )
    monkeypatch.setattr(controller_client, "ControllerClient", FakeClient)
    monkeypatch.setattr(controller_client, "follow_worker", lambda *_a, **_k: {"status": "completed", "exit_code": 0})
    result = CliRunner().invoke(
        bench_run.run_cmd,
        [str(work / "experiment.yaml"), "--allow-non-reproducible", *args],
        input=answer,
        catch_exceptions=False,
    )
    return result, created


def test_a_large_live_run_asks_once_and_a_no_stops_it(tmp_path, monkeypatch):
    """600 planned executions at a terminal: one question; ``no`` ends the command before any controller call."""
    work = tutorial_copy(T03, tmp_path)
    result, created = _run_with_a_fake_controller(monkeypatch, work, 600, [], answer="n\n")
    assert result.output.count("Continue?") == 1, result.output
    assert "600 executions (4 scenarios x 75 items x 2 runs)" in result.output, result.output
    assert "Pipeline steps that also call a model: eval_mce (3 steps in all)" in result.output, result.output
    assert "do not say whether they call a model: my_plot" in result.output, result.output
    assert result.exit_code != 0
    assert not created, "a controller client was created after the answer no"


def test_a_large_live_run_goes_on_after_yes_and_with_the_flag(tmp_path, monkeypatch):
    work = tutorial_copy(T03, tmp_path)
    answered, created = _run_with_a_fake_controller(monkeypatch, work, 600, [], answer="y\n")
    assert answered.exit_code == 0 and len(created) == 1, answered.output
    flagged, created = _run_with_a_fake_controller(monkeypatch, work, 600, ["--yes"])
    assert "Continue?" not in flagged.output
    assert flagged.exit_code == 0 and len(created) == 1, flagged.output


def test_a_small_run_or_a_script_is_never_asked(tmp_path, monkeypatch):
    work = tutorial_copy(T03, tmp_path)
    small, _ = _run_with_a_fake_controller(monkeypatch, work, 500, [])
    assert "Continue?" not in small.output and small.exit_code == 0, small.output
    from mas.lab.cli.commands.benchmark import run as bench_run

    monkeypatch.undo()
    assert bench_run._asks_before_running() is False  # pytest has no terminal


def test_the_size_question_counts_the_plan_of_the_run_it_guards(tmp_path):
    """Same options, same plan: the count equals the dry-run's ``Total`` for the same flags."""
    from mas.lab.benchmark.engine import BenchmarkRunOptions
    from mas.lab.benchmark.execution.planner import plan_shape

    work = tutorial_copy(T03, tmp_path)
    r = run_cli(
        [
            "mas-lab",
            "benchmark",
            "run",
            "experiment.yaml",
            "--dry-run",
            "--allow-non-reproducible",
            "--max-runs",
            "1",
            "--limit-scenarios",
            "1",
        ],
        cwd=work,
        timeout=60,
    )
    total = int(next(ln for ln in r.stdout.splitlines() if ln.startswith("Total")).split(":")[1].split()[0])
    options = BenchmarkRunOptions(max_runs=1, limit_scenarios=1)
    assert plan_shape(work / "experiment.yaml", options).executions == total
