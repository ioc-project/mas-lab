#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The command lifecycle hook: placeholders, no shell, secret into the child only, failures."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mas.library.standard.plugins.hooks.command import CommandHook

CANARY = "canary-token-91c2"


def _ctx(params: dict, *, binding: object | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        params=params, binding=binding, host_env={"PATH": "/usr/bin:/bin"}, reveal=lambda ref: CANARY
    )


def _writer(tmp: Path) -> list[str]:
    script = tmp / "w.py"
    script.write_text(
        "import sys, os\n"
        "line = ' '.join(sys.argv[2:]) + '|' + os.environ.get('TOK', '') + '\\n'\n"
        "open(sys.argv[1], 'a').write(line)\n"
    )
    return [sys.executable, str(script), str(tmp / "out")]


def test_placeholders_are_filled_from_the_event_and_the_binding(tmp_path: Path) -> None:
    b = SimpleNamespace(agent_id="chair", name="committee", address="agntcy/x/chair", did=None, a2a_url="http://h:1")
    CommandHook().on(
        "exposure.opened",
        _ctx({"argv": [*_writer(tmp_path), "{event}", "{agent_id}", "{address}", "[{did}]"]}, binding=b),
    )
    assert (tmp_path / "out").read_text() == "exposure.opened chair agntcy/x/chair []|\n"


def test_a_run_event_has_empty_agent_values(tmp_path: Path) -> None:
    CommandHook().on("run.started", _ctx({"argv": [*_writer(tmp_path), "{event}", "[{agent_id}]"]}))
    assert (tmp_path / "out").read_text() == "run.started []|\n"


def test_the_token_reaches_the_child_environment_only(tmp_path: Path) -> None:
    params = {"argv": [*_writer(tmp_path), "x"], "token": object(), "token_var": "TOK"}
    CommandHook().on("run.started", _ctx(params))
    assert (tmp_path / "out").read_text() == f"x|{CANARY}\n"


def test_a_failing_command_raises_without_its_output(tmp_path: Path) -> None:
    argv = [sys.executable, "-c", f"import sys; sys.stderr.write('{CANARY}'); sys.exit(3)"]
    with pytest.raises(RuntimeError) as exc:
        CommandHook().on("run.started", _ctx({"argv": argv}))
    assert str(exc.value) == "command exited 3" and CANARY not in repr(exc.value)


def test_a_missing_command_and_a_slow_one_fail(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not found"):
        CommandHook().on("run.started", _ctx({"argv": ["no-such-command-here"]}))
    import subprocess

    with pytest.raises(subprocess.TimeoutExpired):
        CommandHook().on(
            "run.started", _ctx({"argv": [sys.executable, "-c", "import time; time.sleep(5)"], "timeout_s": 0.2})
        )


def test_check_wants_token_var_with_a_token() -> None:
    assert CommandHook().check(None, {"argv": ["x"], "token": 1})
    assert CommandHook().check(None, {"argv": ["x"], "token": 1, "token_var": "T"}) == []


def _row(**params: object) -> dict:
    row = {"id": "add-agent", "plugin": "command", "events": ["exposure.opened"], "params": params}
    return {
        "apiVersion": "infra/v1",
        "kind": "LifecycleHook",
        "metadata": {"name": "hooks"},
        "spec": {"hooks": [row]},
    }


def test_the_shipped_plugin_validates_in_an_infra_file() -> None:
    from mas.ctl.validate import validate_data

    good = _row(argv=["./register.sh", "--agent", "{agent_id}"], token={"secret": "org-key"}, token_var="KEY")
    assert validate_data(good, kind="infra", strict=True, resolve_refs=False).ok
    for bad in (_row(), _row(argv=[]), _row(argv=["x"], token="plain-text", token_var="KEY")):
        assert not validate_data(bad, kind="infra", strict=True, resolve_refs=False).ok
