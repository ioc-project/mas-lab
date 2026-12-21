#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""RunSkillScriptPlugin — ToolContract for executing skill support scripts.

Uses portable sandbox library (skill-sandbox) for environment filtering,
resource limits, and path traversal protection.
"""

from __future__ import annotations

import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any

from agentskills import SkillRegistry
from mas.runtime.contracts.session_handles import ids_of
from mas.runtime.contracts.tool_contract import ToolContract
from sandbox import guard_path_traversal, run_command, run_script
from sandbox.runner import CPU_LIMIT_ENV, DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S, MEMORY_LIMIT_ENV

from .skill_plugin_base import (
    failure_reason,
    require_dict_arg,
    require_number_arg,
    require_str_arg,
    require_str_list_arg,
    sanitize_extra_env,
    session_handles,
    skill_resources,
)
from .skill_plugin_registry import SkillPluginRegistry, coerce_skill_impl

logger = logging.getLogger(__name__)

#: The one tool this plugin defines (``list_tools``); ``gov_skill_allowed_tools`` names it from here.
RUN_SKILL_SCRIPT_TOOL = "run_skill_script"


def _tool_limit_env(ctx: Any) -> dict[str, str]:
    """The script limits of the session's ``resource_limit`` governance entry, read from its running spec."""
    out: dict[str, str] = {}
    spec = session_handles(ctx).current_spec or {}
    for entry in spec.get("governance") or []:
        params = entry.get("resource_limit") if isinstance(entry, dict) else None
        if isinstance(params, dict):
            for name, key in (("tool_max_cpu_s", CPU_LIMIT_ENV), ("tool_max_memory_mb", MEMORY_LIMIT_ENV)):
                if params.get(name) is not None:
                    out[key] = str(params[name])
    return out


class RunSkillScriptPlugin(ToolContract):
    """ToolContract providing run_skill_script — executes bundled skill scripts.

    A script runs with its working directory in ``<state_dir>/<session id>/``, never in the
    skill folder, and sees that directory as ``MAS_SKILL_STATE_DIR`` and the skill folder as
    ``MAS_SKILL_DIR``. ``state_dir`` is the infra ``skills_state_dir``; when the host gives none,
    a temporary directory owned by this plugin instance is used.
    """

    kernel_state = True  # reads the session's skill state: needs the live ctx

    def __init__(
        self,
        impl: str = "native",
        base_dir: str | Path | None = None,
        state_dir: str | Path | None = None,
    ) -> None:
        super().__init__()
        self._impl = coerce_skill_impl(impl)
        self._base_dir = Path(base_dir).resolve() if base_dir else None
        self._local_backend_plugin: Any | None = None
        self._state_root: Path | None = Path(state_dir).resolve() if state_dir else None
        # Keys the session directory when the engine gives no session id: unique per plugin instance.
        self._instance_key = uuid.uuid4().hex

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": RUN_SKILL_SCRIPT_TOOL,
                "description": (
                    "Execute a support script from a skill's scripts/ directory, or "
                    "a one-off package command (uvx, npx, bunx, pipx run, deno run, "
                    "go run) given as `command`. Give `script` or `command`, not both. "
                    "Returns stdout, stderr, and exit code. "
                    "Scripts run in a sandboxed environment with resource limits."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "skill": {
                            "type": "string",
                            "description": "Skill name as listed in the catalog.",
                        },
                        "script": {
                            "type": "string",
                            "description": "Script filename, e.g. hello.py or scripts/hello.py (no other path).",
                        },
                        "command": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "One-off command as an argv list, run from the session "
                                'state directory, e.g. ["uvx", "ruff@0.8.0", "check", "x.py"]. '
                                "An argument that is exactly a file of the skill as listed in "
                                "<skill_resources> (e.g. references/rules.md) names that file. "
                                "First item must be uvx, npx, bunx, pipx, deno or go "
                                "(pipx, deno and go require `run`). Pin package versions."
                            ),
                        },
                        "args": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Positional arguments.",
                        },
                        "timeout": {
                            "type": "integer",
                            "description": f"Timeout in seconds (default: {DEFAULT_TIMEOUT_S}, max: {MAX_TIMEOUT_S}).",
                        },
                        "env": {
                            "type": "object",
                            "description": (
                                "Additional environment variables (non-sensitive only). "
                                "Interpreter/loader control variables (PATH, PYTHONPATH, "
                                "LD_PRELOAD, etc.) are rejected."
                            ),
                        },
                        "stdin": {
                            "type": "string",
                            "description": (
                                "Text to feed to the script's stdin (optional). Use this "
                                "for a script documented as reading a reply from stdin — "
                                "passing text via `args` or `env` never reaches it."
                            ),
                        },
                    },
                    "required": ["skill"],
                },
                "semantics": {"concept": "skill", "op": "execute", "subject_arg": "skill"},
            }
        ]

    def on_execute_tool(self, tool_name: str, arguments: dict[str, Any], **kwargs: Any) -> Any:
        if tool_name != RUN_SKILL_SCRIPT_TOOL:
            return None
        ctx = kwargs.get("ctx")
        registry = session_handles(ctx).skill_registry
        session_id = ids_of(ctx)[0]
        backend_plugin = _backend_plugin_from_ctx(
            ctx,
            impl=self._impl,
            base_dir=self._base_dir,
            local_cache=self,
        )
        try:
            skill = require_str_arg(arguments, "skill")
            script = require_str_arg(arguments, "script")
            command = require_str_list_arg(arguments, "command")
            args = require_str_list_arg(arguments, "args")
            env = require_dict_arg(arguments, "env")
            timeout = min(require_number_arg(arguments, "timeout", DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S)
            stdin = require_str_arg(arguments, "stdin")
        except TypeError as exc:
            return {"error": str(exc)}
        if command:
            if script or args:
                return {"error": "Give either `command` or `script`/`args`, not both"}
            return self._run_command(
                skill=skill,
                command=command,
                timeout=timeout,
                extra_env={**sanitize_extra_env(env), **_tool_limit_env(ctx)},
                registry=registry,
                backend_plugin=backend_plugin,
                stdin=stdin,
                session_id=session_id,
            )
        return self._run_script(
            skill=skill,
            script=script,
            args=args,
            timeout=timeout,
            extra_env={**sanitize_extra_env(env), **_tool_limit_env(ctx)},
            registry=registry,
            backend_plugin=backend_plugin,
            stdin=stdin,
            session_id=session_id,
        )

    def on_collect_tools(self, **_: Any) -> list[dict[str, Any]]:
        return self.list_tools()

    def _run_command(
        self,
        skill: str,
        command: list[str],
        timeout: int,
        extra_env: dict[str, str],
        registry: SkillRegistry | None,
        backend_plugin: Any | None,
        stdin: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        if not skill:
            return {"error": "skill is required"}
        record = registry.get(skill) if registry else None
        if record is None:
            available = registry.names() if registry else []
            return {"error": f"Skill {skill!r} not found in registry. Available: {available}"}
        if backend_plugin is not None:
            return {"error": "One-off commands are only supported by the native skill backend"}
        try:
            session_dir = self._session_dir(session_id)
        except OSError as exc:
            return {"error": f"Cannot create the state directory for skill {skill!r}: {failure_reason(exc)}"}
        logger.info("RunSkillScriptPlugin: one-off skill=%r command=%r timeout=%ds", skill, command, timeout)
        try:
            result = run_command(
                resolve_skill_files(command, record.base_dir),
                cwd=session_dir,
                timeout=timeout,
                env_extra={
                    **extra_env,
                    "MAS_SKILL_DIR": str(record.base_dir),
                    "MAS_SKILL_STATE_DIR": str(session_dir),
                },
                stdin=stdin,
            )
        except Exception as exc:
            return {"error": f"Cannot run command {command!r} for skill {skill!r}: {failure_reason(exc)}"}
        return {
            "skill": skill,
            "command": command,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "ok": result.ok,
        }

    def _session_dir(self, session_id: str) -> Path:
        """``<state root>/<session id>``, created on first use. Two sessions never share a directory."""
        if self._state_root is None:
            self._state_root = Path(tempfile.mkdtemp(prefix="mas-skill-state-")).resolve()
        key = session_id if session_id and Path(session_id).name == session_id and session_id not in (".", "..") else ""
        if "\x00" in key or len(key) > 200:  # not a usable folder name: use the instance's own directory
            key = ""
        session_dir = self._state_root / (key or self._instance_key)
        session_dir.mkdir(parents=True, exist_ok=True)
        return session_dir

    def _run_script(
        self,
        skill: str,
        script: str,
        args: list[str],
        timeout: int,
        extra_env: dict[str, str],
        registry: SkillRegistry | None,
        backend_plugin: Any | None,
        stdin: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        if not skill:
            return {"error": "skill is required"}
        if not script:
            return {"error": "script is required"}

        record = registry.get(skill) if registry else None
        if record is None:
            available = registry.names() if registry else []
            return {"error": f"Skill {skill!r} not found in registry. Available: {available}"}
        if record.source_scope == "remote" and record.metadata_dict.get("allow_scripts") != "true":
            library = record.metadata_dict.get("library") or "remote"
            return {
                "error": (
                    f"run_skill_script is refused for remote skill {skill!r} from library {library!r}; "
                    "set trust.allow_scripts on that ArtifactLibraryRegistry entry to opt in"
                )
            }

        if backend_plugin is not None:
            try:
                try:
                    result = backend_plugin.run_script(
                        skill_name=skill,
                        script_name=script,
                        args=args,
                        timeout=timeout,
                        env_extra=extra_env,
                        stdin=stdin,
                    )
                except TypeError:
                    result = backend_plugin.run_script(
                        skill_name=skill,
                        script_name=script,
                        args=args,
                        timeout=timeout,
                        env_extra=extra_env,
                    )
            except Exception as exc:
                return {"error": f"Cannot run script {script!r} for skill {skill!r}: {failure_reason(exc)}"}
            return {
                "skill": skill,
                "script": script,
                "exit_code": result.get("exit_code"),
                "stdout": result.get("stdout", ""),
                "stderr": result.get("stderr", ""),
                "ok": bool(result.get("ok", False)),
            }

        scripts_dir = (record.base_dir / "scripts").resolve()
        if not scripts_dir.is_dir():
            return {"error": f"Skill {skill!r} has no scripts/ directory"}

        # Accept "scripts/<name>" as well as "<name>": one leading "scripts/" is stripped, then the guard.
        script_name = script.removeprefix("scripts/")
        # Path traversal guard
        try:
            script_path = guard_path_traversal(script_name, scripts_dir)
        except (OSError, ValueError):  # a NUL, or a name too long for the filesystem
            script_path = None
        if script_path is None:
            return {"error": f"Invalid script name: {script!r} (must be plain filename, no path separators)"}

        try:
            session_dir = self._session_dir(session_id)
        except OSError as exc:
            return {"error": f"Cannot create the state directory for skill {skill!r}: {failure_reason(exc)}"}

        try:
            is_script = script_path.is_file()
        except (OSError, ValueError):
            is_script = False
        if not is_script:
            available = sorted(p.name for p in scripts_dir.iterdir() if p.is_file())
            return {
                "error": f"Script {script!r} not found in skill {skill!r}/scripts/",
                "available_scripts": available,
            }

        logger.info(
            "RunSkillScriptPlugin: executing skill=%r script=%r args=%r timeout=%ds",
            skill,
            script,
            args,
            timeout,
        )

        # Use sandbox.run_script(). Defensive try/except: args/env are
        # validated upfront (require_str_list_arg/sanitize_extra_env), but a
        # clean {"error": ...} beats an uncaught exception crashing the tool
        # call if the sandbox package ever raises something unexpected
        # (mirrors the try/except already used for the backend_plugin path
        # above).
        try:
            result = run_script(
                script_path=script_path,
                args=args,
                cwd=session_dir,
                timeout=timeout,
                env_extra={
                    **extra_env,
                    "MAS_SKILL_DIR": str(record.base_dir),
                    "MAS_SKILL_STATE_DIR": str(session_dir),
                },
                stdin=stdin,
            )
        except Exception as exc:
            return {"error": f"Cannot run script {script!r} for skill {skill!r}: {failure_reason(exc)}"}

        logger.debug(
            "RunSkillScriptPlugin: exit_code=%d",
            result.exit_code,
        )

        return {
            "skill": skill,
            "script": script,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "ok": result.ok,
        }


def resolve_skill_files(command: list[str], base_dir: Path) -> list[str]:
    """argv for the run: an argument that is a listed skill file (``references/rules.md``) becomes its real path.

    The model sees only relative paths, and the command runs in the session state directory, so this is the
    one place a skill file named in a command meets the skill folder. The launcher (first item) is left as is.
    """
    files = set(skill_resources(base_dir))
    return [command[0]] + [str(base_dir / a) if a in files else a for a in command[1:]]


def _backend_plugin_from_ctx(
    ctx: Any,
    *,
    impl: str,
    base_dir: Path | None,
    local_cache: RunSkillScriptPlugin,
) -> Any | None:
    plugin = getattr(ctx, "skill_backend_plugin", None) if ctx is not None else None
    if plugin is not None:
        return plugin
    if impl == "native":
        return None
    if local_cache._local_backend_plugin is None:
        resolved_base = (base_dir or Path.cwd()).resolve()
        plugin = SkillPluginRegistry(impl=impl).get_plugin(base_dir=resolved_base)
        plugin.discover(resolved_base)
        local_cache._local_backend_plugin = plugin
    return local_cache._local_backend_plugin
