#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which secret store a workspace uses, where it lives, and the resolver built on it. Ctl only."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mas.ctl.secrets.generate import GenerateEntry, generator_for, parse_generate
from mas.ctl.secrets.per_agent import Generation, set_generation
from mas.ctl.secrets.write import generate_file_secret
from mas.ctl.validate.validator import validate_data
from mas.runtime.secrets import SecretError, SecretRefError, SecretResolver
from mas.runtime.xdg import mas_config_dir


def secrets_block(workspace: Any) -> dict[str, Any]:
    """The workspace ``secrets:`` block (``dir``, ``store``, ``allow_loose_permissions``, ``generate``)."""
    data = getattr(workspace, "_data", None)
    block = data.get("secrets") if isinstance(data, dict) else None
    return dict(block) if isinstance(block, dict) else {}


def user_secrets_dir() -> Path:
    """The default store: ``$XDG_CONFIG_HOME/mas/secrets``, one per user, whichever workspace runs."""
    return mas_config_dir() / "secrets"


def legacy_secrets_dir(root: Path) -> Path:
    """The store of earlier releases, inside the workspace."""
    return root / ".mas" / "secrets"


def default_secrets_dir(root: Path) -> Path:
    """The store a workspace with no ``secrets.dir`` uses.

    The user store; except that a deployment which already holds a store in ``<root>/.mas/secrets`` and has
    none in the user folder keeps that one, so it goes on working. ``mas-lab init`` writes the directory into
    ``config.yaml``, after which this fallback is never consulted.
    """
    user, legacy = user_secrets_dir(), legacy_secrets_dir(root)
    return legacy.resolve() if legacy.exists() and not user.exists() else user


def secrets_dir_from_workspace(workspace: Any, *, override: Path | str | None = None) -> Path:
    """*override*, else the block's ``dir`` (relative to the workspace root), else :func:`default_secrets_dir`."""
    if override:
        return Path(override).expanduser().resolve()
    root = Path(getattr(workspace, "root", None) or Path.cwd())
    raw = secrets_block(workspace).get("dir")
    if not raw:
        return default_secrets_dir(root)
    return (root / Path(str(raw)).expanduser()).resolve()


def generate_entries(workspace: Any) -> tuple[GenerateEntry, ...]:
    """The secrets the workspace asks the file store to create when they are missing (``secrets.generate``)."""
    block = secrets_block(workspace)
    if block:  # the config schema is the one check of its shape
        validate_data({"secrets": block}, kind="config", source="config.yaml: secrets").raise_if_failed()
    return parse_generate(block.get("generate"))


def secret_store_kind(workspace: Any, *, override: str | None = None) -> str:
    return str(override or secrets_block(workspace).get("store") or "").strip() or "file"


def build_resolver(
    *,
    directory: Path | str | None = None,
    store: str = "file",
    workspace: Any = None,
    allow_loose_permissions: bool | None = None,
    generate: Sequence[GenerateEntry] | None = None,
) -> SecretResolver:
    """Construct the store plugin and wrap it. Ctl only.

    ``allow_loose_permissions`` defaults to the workspace ``secrets.allow_loose_permissions``. ``generate`` (default:
    the workspace ``secrets.generate``) lists the file store secrets that are made by their generator plugin when
    they are missing.
    """
    kind = (store or "file").strip() or "file"
    entries = generate_entries(workspace) if generate is None else tuple(generate)
    if kind == "env":
        set_generation(None)
        if entries:
            raise SecretRefError("secrets.generate needs the file store; the env store cannot be written")
        from mas.library.standard.plugins.secrets.env_store import EnvSecretStore
        from mas.runtime import hostenv

        return SecretResolver(EnvSecretStore(hostenv.private), ttl_s=0.0)
    if kind == "command":
        from mas.library.standard.plugins.secrets.command_store import CommandSecretStore

        argv = secrets_block(workspace).get("argv")
        if not isinstance(argv, list):
            raise SecretRefError(
                "secrets.store command needs secrets.argv, a list such as [shadictl, get-secret, --key, '{name}']"
            )
        try:
            return SecretResolver(CommandSecretStore(argv), ttl_s=0.0)
        except ValueError as exc:
            raise SecretRefError(str(exc)) from None
    if kind != "file":
        raise SecretRefError(f"unknown secret store {kind!r}; use file, env or command")
    from mas.library.standard.plugins.secrets.file_store import FileSecretStore

    if allow_loose_permissions is None:
        allow_loose_permissions = secrets_block(workspace).get("allow_loose_permissions") is True
    path = secrets_dir_from_workspace(workspace, override=directory)
    for entry in entries:
        generator_for(entry.type)  # an unknown type is refused before anything is written
    for entry in entries:
        try:
            generate_file_secret(path, entry.name, entry.type, entry.params)
        except (PermissionError, SecretError) as exc:
            raise SecretRefError(f"secrets.generate cannot write {entry.name!r}: {exc}") from None
    set_generation(Generation(path, entries))
    return SecretResolver(FileSecretStore(path, allow_loose_permissions=allow_loose_permissions))


def install_process_resolver(
    *,
    directory: Path | str | None = None,
    store: str | None = None,
    workspace: Any = None,
) -> SecretResolver:
    """Build the store and install it as the process resolver (a later call replaces it)."""
    from mas.runtime.secrets import set_process_resolver

    ws = workspace
    if ws is None:
        from mas.ctl.workspace.config import WorkspaceConfig

        ws = WorkspaceConfig.load()
    kind = secret_store_kind(ws, override=store)
    resolver = build_resolver(directory=directory, store=kind, workspace=ws)
    set_process_resolver(resolver)
    return resolver
