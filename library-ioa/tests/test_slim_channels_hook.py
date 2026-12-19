#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``slim-channels``: the channel manager is driven through a fake ``slimctl`` that records its argv and keeps state."""

from __future__ import annotations

import json
import logging
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from library_ioa.plugins.slim.channels import SlimChannelsHook, SlimCtlError
from mas.ctl.hooks import Binding, HookContext, RunBinding
from mas.runtime.secrets import SecretRef

PEM = "-----BEGIN PRIVATE KEY-----\nCANARY-PEM-9f2c\n-----END PRIVATE KEY-----\n"
KEYREF = SecretRef(name="owner")
FAKE = f"""#!{sys.executable}
import json, os, sys
home = os.environ["HOME"]
state_file = os.path.join(home, "state.json")
state = json.load(open(state_file)) if os.path.exists(state_file) else {{"channels": {{}}}}
argv = sys.argv[1:]
key = argv[argv.index("--key") + 1] if "--key" in argv else None
with open(os.path.join(home, "calls.jsonl"), "a") as log:
    log.write(json.dumps({{"argv": argv, "env": sorted(os.environ), "key": open(key).read() if key else None,
                          "key_mode": oct(os.stat(key).st_mode & 0o777) if key else None, "key_path": key}}) + "\\n")
if os.path.exists(os.path.join(home, "fail")):
    sys.stderr.write(open(os.path.join(home, "fail")).read())
    sys.exit(3)
sub = argv[[i for i, a in enumerate(argv) if a in ("list-channels", "list-participants", "create-channel",
      "add-participant", "delete-participant", "delete-channel")][0]:]
cmd, rest = sub[0], [a for a in sub[1:] if not a.startswith("--")]
if cmd == "list-channels":
    print("Channels (%d):" % len(state["channels"]))
    for name in state["channels"]:
        print("  - %s (owner: did:key:z6Mk)" % name)
elif cmd == "list-participants":
    print("Participants (%d):" % len(state["channels"][rest[0]]))
    for p in state["channels"][rest[0]]:
        print("  - " + p)
elif cmd == "create-channel":
    state["channels"][rest[0]] = []
elif cmd == "add-participant":
    state["channels"][rest[0]].append(rest[1])
elif cmd == "delete-participant":
    state["channels"][rest[0]].remove(rest[1])
elif cmd == "delete-channel":
    del state["channels"][rest[0]]
json.dump(state, open(state_file, "w"))
"""
PARAMS = {"server": "cm.example:10356", "owner_key": KEYREF, "audience": "acme/prod/channel-manager"}


class Env:
    def __init__(self, home: Path) -> None:
        self.home = home
        (home / "bin").mkdir()
        exe = home / "bin" / "slimctl"
        exe.write_text(FAKE)
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        self.host_env = {"PATH": f"{home / 'bin'}:/usr/bin:/bin", "HOME": str(home), "SECRET_TOKEN": "leaky-env-value"}
        self.records: list[logging.LogRecord] = []

    def calls(self) -> list[dict[str, Any]]:
        path = self.home / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def verbs(self) -> list[str]:
        known = {
            "list-channels",
            "list-participants",
            "create-channel",
            "add-participant",
            "delete-participant",
            "delete-channel",
        }
        return [next(a for a in c["argv"] if a in known) for c in self.calls()]

    def state(self) -> dict[str, list[str]]:
        path = self.home / "state.json"
        return json.loads(path.read_text())["channels"] if path.exists() else {}


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _run(*ids: str, name: str = "Team Mas") -> RunBinding:
    agents = tuple(Binding(agent_id=i, address=f"acme/prod/svc/{i}") for i in ids)
    return RunBinding(name=name, agents=agents)


def _ctx(env: Env, event: str, run: RunBinding, agent: str | None = None, **params: Any) -> HookContext:
    logger = logging.getLogger("test.slim-channels")
    logger.addHandler(type("H", (logging.Handler,), {"emit": lambda self, r: env.records.append(r)})())
    binding = next((b for b in run.agents if b.agent_id == agent), None)
    return HookContext(
        event=event,
        hook_id="routes",
        params={**PARAMS, **params},
        run=run,
        binding=binding,
        infra=None,  # type: ignore[arg-type]
        reveal=lambda ref: PEM,
        host_env=env.host_env,
        log=logger,
    )


def _fire(
    env: Env, hook: SlimChannelsHook, event: str, run: RunBinding, agent: str | None = None, **params: Any
) -> None:
    hook.on(event, _ctx(env, event, run, agent, **params))


def test_open_creates_the_channel_and_adds_the_participant(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    _fire(env, hook, "agent.opened", run, "a")
    assert env.state() == {"acme/prod/team-mas": ["acme/prod/svc.a"]}
    create = next(c["argv"] for c in env.calls() if "create-channel" in c["argv"])
    assert create[:5] == ["channel-manager", "--server", "cm.example:10356", "--timeout", "15s"]
    assert create[create.index("--audience") + 1] == "acme/prod/channel-manager"
    assert "acme/prod/team-mas" in create


def test_second_agent_joins_without_recreating(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    _fire(env, hook, "agent.opened", run, "a")
    _fire(env, hook, "agent.opened", run, "b")
    assert env.verbs().count("create-channel") == 1
    assert env.state()["acme/prod/team-mas"] == ["acme/prod/svc.a", "acme/prod/svc.b"]


def test_open_twice_is_a_no_op(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    _fire(env, hook, "agent.opened", run, "a")
    before = env.verbs().copy()
    _fire(env, hook, "agent.opened", run, "a")
    changes = {"create-channel", "add-participant", "delete-participant", "delete-channel"}
    assert [v for v in env.verbs()[len(before) :] if v in changes] == []
    assert env.state()["acme/prod/team-mas"] == ["acme/prod/svc.a"]


def test_close_removes_the_participant_then_the_empty_channel(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    for agent in "ab":
        _fire(env, hook, "agent.opened", run, agent)
    _fire(env, hook, "agent.closed", run, "a")
    assert env.state() == {"acme/prod/team-mas": ["acme/prod/svc.b"]}
    _fire(env, hook, "agent.closed", run, "b")
    assert env.state() == {}


def test_close_of_something_missing_is_a_no_op(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    _fire(env, hook, "agent.closed", run, "a")
    assert env.verbs() == ["list-channels"]
    _fire(env, hook, "agent.opened", run, "b")
    _fire(env, hook, "agent.closed", run, "a")  # a channel exists, a is not in it
    assert "delete-participant" not in env.verbs()
    assert env.state() == {"acme/prod/team-mas": ["acme/prod/svc.b"]}


def test_a_single_agent_needs_no_group(env: Env) -> None:
    _fire(env, SlimChannelsHook(), "agent.opened", _run("a"), "a")
    assert env.calls() == []


def test_an_agent_without_an_address_is_skipped(env: Env) -> None:
    run = RunBinding(name="m", agents=(Binding(agent_id="a", address="acme/prod/svc/a"), Binding(agent_id="b")))
    _fire(env, SlimChannelsHook(), "agent.opened", run, "b", channel="acme/prod/g")
    assert env.calls() == []


def test_explicit_list_replaces_the_derived_one_and_runs_on_run_events(env: Env) -> None:
    run, hook = _run("a", "b"), SlimChannelsHook()
    extra = {"channel": "acme/prod/ops", "participants": ["acme/prod/x", "acme/prod/y"]}
    _fire(env, hook, "agent.opened", run, "a", **extra)
    assert env.calls() == []
    _fire(env, hook, "run.started", run, **extra)
    assert env.state() == {"acme/prod/ops": ["acme/prod/x", "acme/prod/y"]}
    _fire(env, hook, "run.ended", run, **extra)
    assert env.state() == {}


def test_check_reports_what_the_mas_lacks() -> None:
    hook = SlimChannelsHook()
    run = RunBinding(name="m", agents=(Binding(agent_id="a", address="o/n/s/a"), Binding(agent_id="b")))
    assert any("'b' has no SLIM address" in p for p in hook.check(run, PARAMS))
    assert hook.check(run, {**PARAMS, "participants": ["o/n/x"]}) == []
    assert hook.check(run, {**PARAMS, "participants": ["bad"], "channel": "bad"}) != []
    assert hook.check(_run("a", "b"), PARAMS) == []


def test_argv_is_an_array_with_a_minimal_env_and_the_key_in_a_private_file(env: Env) -> None:
    _fire(
        env,
        SlimChannelsHook(),
        "agent.opened",
        _run("a", "b"),
        "a",
        config="/etc/slimctl.yaml",
        tls={"ca_file": "/ca.pem", "insecure_skip_verify": True},
    )
    for call in env.calls():
        assert "SECRET_TOKEN" not in call["env"]
        assert set(call["env"]) <= {
            "PATH",
            "HOME",
            "LANG",
            "LC_ALL",
            "TMPDIR",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "__CF_USER_TEXT_ENCODING",
            "LC_CTYPE",
        }
        assert "CANARY-PEM" not in " ".join(call["argv"])
        assert (
            "--config" in call["argv"]
            and "--tls.ca_file" in call["argv"]
            and "--tls.insecure_skip_verify" in call["argv"]
        )
    signed = [c for c in env.calls() if c["key"]]
    assert signed and all(c["key"] == PEM and c["key_mode"] == "0o600" for c in signed)
    assert not Path(signed[0]["key_path"]).exists()  # removed when the call ends


def test_no_shell_is_used(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    seen: list[dict[str, Any]] = []
    real = subprocess.run

    def spy(argv: Any, **kw: Any):
        seen.append({"argv": argv, **kw})
        return real(argv, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    _fire(env, SlimChannelsHook(), "agent.opened", _run("a", "b"), "a", channel="acme/prod/g;touch pwned")
    assert seen and all(isinstance(s["argv"], list) and not s.get("shell") for s in seen)
    assert not (env.home / "pwned").exists()


def test_failure_raises_a_typed_error_without_secrets(env: Env) -> None:
    (env.home / "fail").write_text(PEM)  # the tool echoes the key it was given
    with pytest.raises(SlimCtlError) as caught:
        _fire(env, SlimChannelsHook(), "agent.opened", _run("a", "b"), "a")
    assert "CANARY" not in str(caught.value) and "exited 3" in str(caught.value)
    assert all("CANARY" not in r.getMessage() for r in env.records)


def test_missing_binary_and_timeout(env: Env) -> None:
    with pytest.raises(SlimCtlError, match="not installed"):
        _fire(env, SlimChannelsHook(), "agent.opened", _run("a", "b"), "a", slimctl="no-such-slimctl")
    sleeper = env.home / "bin" / "slimctl"
    sleeper.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    ctx = _ctx(env, "agent.opened", _run("a", "b"), "a", timeout_s=0.2)
    import library_ioa.plugins.slim.channels as routes

    original = routes.subprocess.run
    routes.subprocess.run = lambda *a, **k: original(*a, **{**k, "timeout": 0.3})  # type: ignore[assignment]
    try:
        with pytest.raises(SlimCtlError, match="timed out"):
            SlimChannelsHook().on("agent.opened", ctx)
    finally:
        routes.subprocess.run = original  # type: ignore[assignment]


def test_output_is_capped(env: Env) -> None:
    big = env.home / "bin" / "slimctl"
    big.write_text(f"#!{sys.executable}\nprint('x' * 500000)\n")
    from library_ioa.plugins.slim.channels import MAX_OUTPUT, _Ctl

    with _Ctl(_ctx(env, "agent.opened", _run("a", "b"), "a")) as ctl:
        assert len(ctl.run("list-channels")) == MAX_OUTPUT
