#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for RunSkillScriptPlugin — ToolContract shell execution of skill scripts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentskills.registry import SkillRecord, SkillRegistry
from mas.library.skills.plugins.plugin_skills_native import NativeSkillPlugin
from mas.library.skills.plugins.sk_shell import RunSkillScriptPlugin
from mas.library.skills.plugins.system_tools import RunSkillScriptSystemPlugin
from mas.runtime.contracts.session_handles import SessionHandles
from mas.runtime.system_plugins import SessionContext


def _registry_with_scripts(tmp_path: Path, name: str = "my-skill") -> SkillRegistry:
    skill_dir = tmp_path / name
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        f"---\nname: {name}\ndescription: Does something.\n---\n# Body\n",
        encoding="utf-8",
    )
    scripts_dir = skill_dir / "scripts"
    scripts_dir.mkdir()
    # Write a simple Python script
    (scripts_dir / "hello.py").write_text("import sys\nprint('hello', *sys.argv[1:])\n", encoding="utf-8")
    # Write a script that exits non-zero
    (scripts_dir / "fail.py").write_text("import sys; sys.exit(1)\n", encoding="utf-8")

    reg = SkillRegistry()
    reg.register(SkillRecord(name=name, description="Does something.", path=skill_md))
    return reg


class _FakeCtx:
    def __init__(self, registry: SkillRegistry | None = None, session_id: str = "sess-1"):
        self.handles = SessionHandles(session_id=session_id, skill_registry=registry)


# ---------------------------------------------------------------------------
# run_skill_script — basic execution
# ---------------------------------------------------------------------------


def test_run_python_script_success(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py"},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    assert result["exit_code"] == 0
    assert "hello" in result["stdout"]


def test_run_python_script_with_stdin(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "echo_stdin.py").write_text("import sys\nprint(sys.stdin.read(), end='')\n", encoding="utf-8")
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "echo_stdin.py", "stdin": "raw_reject: 15\n"},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    assert "raw_reject: 15" in result["stdout"]


def test_run_python_script_with_args(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "args": ["world", "foo"]},
        ctx=_FakeCtx(reg),
    )
    assert "world" in result["stdout"]
    assert "foo" in result["stdout"]


def test_run_script_nonzero_exit(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "fail.py"},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is False
    assert result["exit_code"] == 1


# ---------------------------------------------------------------------------
# Security guards
# ---------------------------------------------------------------------------


def test_traversal_via_path_separator_rejected(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "../SKILL.md"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    # Should reject path with directory component
    assert "plain filename" in result["error"] or "escapes" in result["error"]


def test_script_not_found_lists_available(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "nonexistent.py"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "available_scripts" in result
    assert "hello.py" in result["available_scripts"]


def test_skill_without_scripts_dir(tmp_path: Path):
    skill_dir = tmp_path / "no-scripts"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: no-scripts\ndescription: x\n---\n", encoding="utf-8")
    reg = SkillRegistry()
    reg.register(SkillRecord(name="no-scripts", description="x", path=skill_md))
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "no-scripts", "script": "foo.py"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "no scripts/" in result["error"]


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def test_missing_skill_arg(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool("run_skill_script", {"script": "hello.py"}, ctx=_FakeCtx(reg))
    assert "error" in result


def test_missing_script_arg(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool("run_skill_script", {"skill": "my-skill"}, ctx=_FakeCtx(reg))
    assert "error" in result


def test_non_string_args_element_rejected(tmp_path: Path):
    """A malformed call (args bypassing JSON-schema validation, e.g. ints
    instead of strings) must be rejected with a clean error -- not crash
    with an uncaught TypeError deep inside subprocess.run()."""
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "args": [1, 2]},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "must all be strings" in result["error"]


def test_non_list_args_rejected(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "args": "not-a-list"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "must be a list" in result["error"]


def test_non_dict_env_rejected(tmp_path: Path):
    """dict(env) on a non-dict value (e.g. a string) would otherwise raise
    an uncaught ValueError/TypeError instead of a clean tool error."""
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "env": "not-a-dict"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "must be a dict" in result["error"]


def test_non_numeric_timeout_rejected(tmp_path: Path):
    """int(timeout) on a non-numeric value would otherwise raise an
    uncaught ValueError instead of a clean tool error."""
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "timeout": "soon"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "must be a number" in result["error"]


def test_bool_timeout_rejected(tmp_path: Path):
    """bool is a subclass of int in Python -- explicitly reject it so
    `timeout: true` doesn't silently become `timeout=1`."""
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "timeout": True},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "must be a number" in result["error"]


def test_unknown_skill(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "ghost", "script": "hello.py"},
        ctx=_FakeCtx(reg),
    )
    assert "error" in result
    assert "ghost" in result["error"]


def test_no_registry():
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "x", "script": "y.py"},
        ctx=_FakeCtx(None),
    )
    assert "error" in result


# ---------------------------------------------------------------------------
# on_collect_tools schema
# ---------------------------------------------------------------------------


def test_list_tools_schema():
    plugin = RunSkillScriptPlugin()
    tools = plugin.list_tools()
    assert len(tools) == 1
    assert tools[0]["name"] == "run_skill_script"
    params = tools[0]["parameters"]
    assert "skill" in params["properties"]
    assert "script" in params["properties"]
    assert "args" in params["properties"]
    assert "timeout" in params["properties"]
    assert "env" in params["properties"]  # extra env support
    assert "stdin" in params["properties"]
    assert "command" in params["properties"]  # one-off launcher commands
    assert set(params["required"]) == {"skill"}
    assert tools[0]["semantics"] == {
        "concept": "skill",
        "op": "execute",
        "subject_arg": "skill",
    }


# ---------------------------------------------------------------------------
# Sandbox — environment sanitization
# ---------------------------------------------------------------------------


def test_sanitized_env_strips_sensitive_vars(tmp_path: Path):
    """Scripts should NOT receive API keys or other sensitive env vars."""
    import os

    # Inject a fake sensitive variable
    os.environ["FAKE_SECRET_TOKEN"] = "my-secret"

    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    # Script that prints all env vars — we verify the secret isn't there
    (scripts_dir / "dump_env.py").write_text(
        "import os, json; print(json.dumps(dict(os.environ)))\n",
        encoding="utf-8",
    )
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "dump_env.py"},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    import json

    env_in_script = json.loads(result["stdout"])
    assert "FAKE_SECRET_TOKEN" not in env_in_script, "sensitive env var must not leak into script subprocess"

    del os.environ["FAKE_SECRET_TOKEN"]


def test_extra_env_passed_through(tmp_path: Path):
    """Caller-provided extra_env is available to the script."""
    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "show_env.py").write_text(
        "import os; print(os.environ.get('MY_CONFIG', 'MISSING'))\n",
        encoding="utf-8",
    )
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "show_env.py", "env": {"MY_CONFIG": "hello"}},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    assert "hello" in result["stdout"]


def test_extra_env_rejects_denylisted_overrides(tmp_path: Path):
    """Model-supplied env overrides must not touch interpreter/loader control vars.

    PATH, PYTHONPATH, LD_PRELOAD, etc. can subvert the sandbox (e.g. injecting
    a malicious shared library or substituting a trusted binary) — these keys
    must be silently dropped, not merged into the subprocess environment.
    """
    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "show_env.py").write_text(
        "import os, json; print(json.dumps({"
        "'PATH': os.environ.get('PATH', ''), "
        "'LD_PRELOAD': os.environ.get('LD_PRELOAD', 'MISSING'), "
        "}))\n",
        encoding="utf-8",
    )
    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {
            "skill": "my-skill",
            "script": "show_env.py",
            "env": {"PATH": "/tmp/evil", "LD_PRELOAD": "/tmp/mal.so"},
        },
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    import json

    env_in_script = json.loads(result["stdout"])
    assert env_in_script["PATH"] != "/tmp/evil"
    assert env_in_script["LD_PRELOAD"] == "MISSING"


def test_script_runs_in_session_state_dir_not_skill_folder(tmp_path: Path):
    """cwd is <state_dir>/<session id>; the script sees the state and skill folders in its environment."""
    import json

    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "show_cwd.py").write_text(
        "import json, os\n"
        "print(json.dumps({'cwd': os.getcwd(), 'state': os.environ.get('MAS_SKILL_STATE_DIR'),"
        " 'skill': os.environ.get('MAS_SKILL_DIR')}))\n",
        encoding="utf-8",
    )
    state_root = tmp_path / "state"
    plugin = RunSkillScriptPlugin(state_dir=state_root)
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "show_cwd.py"},
        ctx=_FakeCtx(reg, session_id="sess-1"),
    )
    assert result["ok"] is True
    seen = json.loads(result["stdout"])
    session_dir = (state_root / "sess-1").resolve()
    assert seen["cwd"] == str(session_dir)
    assert seen["state"] == str(session_dir)
    assert seen["skill"] == str((tmp_path / "my-skill").resolve())
    assert session_dir.is_dir()


def test_script_accepts_scripts_prefix_and_plain_name(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin(state_dir=tmp_path / "state")
    for script in ("hello.py", "scripts/hello.py"):
        result = plugin.on_execute_tool(
            "run_skill_script",
            {"skill": "my-skill", "script": script, "args": ["x"]},
            ctx=_FakeCtx(reg),
        )
        assert result["ok"] is True, script
        assert "hello x" in result["stdout"]


def test_traversal_and_nested_paths_still_refused(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "a").mkdir()
    (scripts_dir / "a" / "b.py").write_text("print('nested ran')\n", encoding="utf-8")
    (tmp_path / "my-skill" / "outside.py").write_text("print('outside ran')\n", encoding="utf-8")
    plugin = RunSkillScriptPlugin(state_dir=tmp_path / "state")
    for script in ("../outside.py", "a/b.py", "scripts/a/b.py", "scripts/../outside.py"):
        result = plugin.on_execute_tool(
            "run_skill_script",
            {"skill": "my-skill", "script": script},
            ctx=_FakeCtx(reg),
        )
        assert "error" in result, script
        assert "Invalid script name" in result["error"], script
        assert "ran" not in result.get("stdout", ""), script


def test_two_sessions_get_two_directories(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    scripts_dir = tmp_path / "my-skill" / "scripts"
    (scripts_dir / "show_cwd.py").write_text("import os; print(os.getcwd())\n", encoding="utf-8")
    plugin = RunSkillScriptPlugin(state_dir=tmp_path / "state")
    cwds = []
    for session in ("sess-a", "sess-b"):
        result = plugin.on_execute_tool(
            "run_skill_script",
            {"skill": "my-skill", "script": "show_cwd.py"},
            ctx=_FakeCtx(reg, session_id=session),
        )
        assert result["ok"] is True
        cwds.append(result["stdout"].strip())
    assert cwds[0] != cwds[1]
    assert cwds[0].endswith("sess-a") and cwds[1].endswith("sess-b")


# ---------------------------------------------------------------------------
# run_skill_script -- routed through an injected backend plugin
# (this is the code path actually used for the ADK/LangChain backends; see
# _backend_plugin_from_ctx() in sk_shell.py -- the native tests above all
# exercise the `backend_plugin is None` branch only)
# ---------------------------------------------------------------------------


def test_run_script_via_injected_backend_plugin_executes_for_real(tmp_path: Path):
    """End-to-end: command execution actually runs when routed through a
    backend plugin (ctx.skill_backend_plugin), not just when native's
    inline sandbox.run_script() call is used directly."""
    reg = _registry_with_scripts(tmp_path)

    # NativeSkillPlugin's own discovery (independent of the SkillRegistry
    # above, which only gates the tool's up-front existence check) looks
    # under <base_dir>/skills/<name>/, not <base_dir>/<name>/ directly.
    backend_skill_dir = tmp_path / "skills" / "my-skill"
    backend_scripts_dir = backend_skill_dir / "scripts"
    backend_scripts_dir.mkdir(parents=True)
    (backend_skill_dir / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: Does something.\n---\n# Body\n",
        encoding="utf-8",
    )
    (backend_scripts_dir / "hello.py").write_text("import sys\nprint('hello', *sys.argv[1:])\n", encoding="utf-8")
    backend_plugin = NativeSkillPlugin(base_dir=tmp_path)
    backend_plugin.discover(tmp_path)

    ctx = _FakeCtx(reg)
    ctx.skill_backend_plugin = backend_plugin

    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "args": ["via-backend"]},
        ctx=ctx,
    )

    assert result["ok"] is True
    assert result["exit_code"] == 0
    assert "hello" in result["stdout"]
    assert "via-backend" in result["stdout"]


def test_run_script_via_injected_backend_plugin_wraps_exceptions(tmp_path: Path):
    """If the backend plugin raises (e.g. skill not discovered, bad config),
    the tool must return a structured error, not propagate the exception."""
    reg = _registry_with_scripts(tmp_path)

    class _BrokenBackend:
        def run_script(self, **_: Any) -> dict[str, Any]:
            raise RuntimeError("backend exploded")

    ctx = _FakeCtx(reg)
    ctx.skill_backend_plugin = _BrokenBackend()

    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py"},
        ctx=ctx,
    )

    assert "error" in result
    assert "backend exploded" in result["error"]


# ---------------------------------------------------------------------------
# Sandbox helpers — now in skill-sandbox package
# ---------------------------------------------------------------------------


def test_build_safe_env_strips_secrets():
    import os

    from sandbox.runner import _build_safe_env

    os.environ["MY_APIKEY"] = "secret123"
    env = _build_safe_env(Path("/tmp"), {})
    assert "MY_APIKEY" not in env
    del os.environ["MY_APIKEY"]


def test_build_safe_env_includes_pwd():
    from sandbox.runner import _build_safe_env

    env = _build_safe_env(Path("/my/skill/dir"), {})
    assert env["PWD"] == "/my/skill/dir"


def test_build_safe_env_merges_extra():
    from sandbox.runner import _build_safe_env

    env = _build_safe_env(Path("/tmp"), {"MY_CONF": "value"})
    assert env["MY_CONF"] == "value"


def test_posix_set_limits_is_callable():
    # The limits are for a child about to exec. They cannot be raised again, so applying them
    # here would cap the memory and CPU time of the whole test run: apply them in a child.
    import subprocess
    import sys

    code = "from sandbox.runner import _posix_set_limits; _posix_set_limits()"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------------------
# run_skill_script — one-off commands (uvx, npx, ...)
# ---------------------------------------------------------------------------


def test_one_off_command_runs_in_session_state_dir(tmp_path: Path, monkeypatch):
    reg = _registry_with_scripts(tmp_path)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uvx = fake_bin / "uvx"
    uvx.write_text('#!/bin/sh\necho "$PWD|$MAS_SKILL_DIR|$*"\n')
    uvx.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    state_root = tmp_path / "state"
    result = RunSkillScriptPlugin(state_dir=state_root).on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "command": ["uvx", "ruff@0.8.0", "check", "."]},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is True
    cwd, skill_dir, argv = result["stdout"].strip().split("|")
    assert Path(cwd).resolve().parent == state_root.resolve()
    assert Path(skill_dir).resolve() == (tmp_path / "my-skill").resolve()
    assert argv == "ruff@0.8.0 check ."


def test_one_off_command_rejects_other_executables(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    result = RunSkillScriptPlugin().on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "command": ["bash", "-c", "id"]},
        ctx=_FakeCtx(reg),
    )
    assert result["ok"] is False
    assert "must start with one of" in result["stderr"]


def test_command_and_script_are_exclusive(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    result = RunSkillScriptPlugin().on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "script": "hello.py", "command": ["uvx", "x"]},
        ctx=_FakeCtx(reg),
    )
    assert "not both" in result["error"]


def test_one_off_command_needs_a_known_skill(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    plugin = RunSkillScriptPlugin()
    command = ["uvx", "ruff@0.8.0"]
    missing = plugin.on_execute_tool("run_skill_script", {"skill": "", "command": command}, ctx=_FakeCtx(reg))
    assert missing == {"error": "skill is required"}
    unknown = plugin.on_execute_tool("run_skill_script", {"skill": "nope", "command": command}, ctx=_FakeCtx(reg))
    assert "not found in registry" in unknown["error"]


def test_one_off_command_not_supported_by_other_backends(tmp_path: Path):
    reg = _registry_with_scripts(tmp_path)
    ctx = _FakeCtx(reg)
    ctx.skill_backend_plugin = object()
    result = RunSkillScriptPlugin().on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "command": ["uvx", "ruff@0.8.0"]},
        ctx=ctx,
    )
    assert "native skill backend" in result["error"]


def test_one_off_command_sandbox_error_is_reported(tmp_path: Path, monkeypatch):
    reg = _registry_with_scripts(tmp_path)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("mas.library.skills.plugins.sk_shell.run_command", boom)
    result = RunSkillScriptPlugin().on_execute_tool(
        "run_skill_script",
        {"skill": "my-skill", "command": ["uvx", "ruff@0.8.0"]},
        ctx=_FakeCtx(reg),
    )
    assert "Cannot run command" in result["error"]
    assert "boom" in result["error"]


def test_session_state_dir_reaches_plugin_through_system_plugin(tmp_path: Path):
    """The infra skills_state_dir travels SessionContext -> system plugin -> RunSkillScriptPlugin."""
    session = SessionContext(skills_state_dir=tmp_path / "state")
    plugin = RunSkillScriptSystemPlugin().make_instance(session)
    assert plugin._state_root == (tmp_path / "state").resolve()
