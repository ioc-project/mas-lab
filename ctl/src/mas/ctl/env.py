#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Load .env for ctl CLI and lab runs."""

from __future__ import annotations

import logging
from pathlib import Path

from mas.runtime import settings
from mas.runtime.entrypoint import install_host_environment
from mas.runtime.envkeys import declare_lab_keys
from mas.runtime.workspace_config import find_project_root

logger = logging.getLogger(__name__)


def huggingface_token(
    *,
    token: str | None = None,
    token_file: str | Path | None = None,
) -> str:
    """Resolve a Hugging Face token. ``--token`` wins, then ``--token-file``, then secret ``hf``."""
    explicit = (token or "").strip()
    if explicit:
        return explicit
    if token_file:
        path = Path(token_file).expanduser()
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            raise ValueError(f"token file {path} is empty")
        return text
    from mas.runtime.secrets import SecretMissing, SecretRef, current_resolver

    try:
        return current_resolver().reveal(SecretRef(name="hf"))
    except SecretMissing as exc:
        raise ValueError("Hugging Face token is required (--token, --token-file, or secret hf)") from exc


_warned_overrides: set[tuple[str, str]] = set()


def warn_env_override(name: str, value: str, *, replaces: str) -> None:
    """Log once per value when an environment variable supersedes declared configuration."""
    if (name, value) in _warned_overrides:
        return
    _warned_overrides.add((name, value))
    logger.warning(
        "Environment override %s=%s replaces %s. Declare it in the manifest or "
        "workspace config.yaml, or pass the CLI flag, to keep runs reproducible.",
        name,
        value,
        replaces,
    )


_ENV_MODEL_VARS = ("MAS_CTL_MODEL", "MAS_LLM_MODEL")


def env_model_override(*, replaces: str = "the declared model") -> str | None:
    """Last-resort model id from ``MAS_CTL_MODEL``, then ``MAS_LLM_MODEL``.

    Empty values are ignored. Logs once per value via :func:`warn_env_override`.
    """
    for env_name in _ENV_MODEL_VARS:
        token = settings.get(env_name).strip()
        if token:
            warn_env_override(env_name, token, replaces=replaces)
            return token
    return None


_warned_endpoints: set[tuple[str, str]] = set()


def warn_endpoint_from_env(var: str, value: str) -> None:
    """Warn once that an address came from the shell, so the API key follows it to that host."""
    from urllib.parse import urlparse

    host = urlparse(value).netloc.rsplit("@", 1)[-1] or "(unparsed)"
    key = (var, host)
    if key in _warned_endpoints:
        return
    _warned_endpoints.add(key)
    logger.warning(
        "LLM address comes from the environment variable %s (host %s): the API key for this endpoint is "
        "sent to that host. Unset %s to use the address in the file.",
        var,
        host,
        var,
    )


def load_dotenv(
    *,
    cwd: Path | None = None,
    manifest_dir: Path | None = None,
    explicit: Path | None = None,
    override: bool = False,
) -> Path | None:
    """Locate a dotenv file. Does not export values into ``os.environ``.

    Non-secret ``MAS_LLM_*`` keys join the run settings (the shell wins over the file).
    Use ``mas-ctl secrets import-env`` to copy secrets into the file store.
    """
    del override  # previously forwarded to python-dotenv; values must not enter the process env
    seen: set[Path] = set()
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    base = cwd or Path.cwd()
    from mas.ctl.workspace.config import WorkspaceConfig

    workspace = WorkspaceConfig.load(base)
    if workspace.dotenv_name and workspace.root is not None:  # ``mas_ctl.env`` names it; ``.env`` stays the fallback
        candidates.append(workspace.root / workspace.dotenv_name)
    candidates.append(base / ".env")
    if manifest_dir:
        candidates.append(manifest_dir / ".env")
        lab_root = find_project_root(manifest_dir)
        if lab_root is not None:
            candidates.append(lab_root / ".env")

    for path in candidates:
        resolved = path.resolve()
        if not resolved.is_file() or resolved in seen:
            continue
        seen.add(resolved)
        _overlay_non_secret_dotenv(resolved)
        return resolved
    return None


def _overlay_non_secret_dotenv(path: Path) -> None:
    from dotenv import dotenv_values
    from mas.library.standard.lib.llm_scheduler import ENV_OVERRIDES

    # Only the non-secret LLM model, cache, retry and pacing keys (the ones a ``.env`` could always set); the shell
    # wins over the file, as with any dotenv loader. ``settings.snapshot()`` holds the shell's values, so they are
    # laid over the file's.
    keys = {
        "MAS_CTL_MODEL",
        "MAS_LLM_MODEL",
        "MAS_LLM_CACHE",
        "MAS_LLM_HTTP_RETRIES",
        "MAS_LLM_HTTP_RETRY_BACKOFF",
        *ENV_OVERRIDES,
    }
    file_values = {k: v for k, v in dotenv_values(path).items() if v and k in keys}
    if file_values:
        settings.install_default({**file_values, **settings.snapshot()})


def install_run_settings() -> dict[str, str]:
    """The one read of the host environment for the run settings, at the start of a command line.

    Installs the host, then makes what it holds the process default (``mas.runtime.settings``). Everything
    below the entry point reads the settings, never the environment.
    """
    values = settings.from_host(install_host_environment())
    declare_lab_keys(key for key in values if key.startswith(settings.RUN_PREFIX))  # a lab child gets them too
    settings.install_default(values)
    return values
