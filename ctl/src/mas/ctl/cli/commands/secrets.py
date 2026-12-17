#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl secrets — init, set, generate, list, import-env, migrate. Never prints a value."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from mas.ctl.secrets.inspect import list_secret_refs
from mas.ctl.secrets.migrate import make_secrets_explicit, migrate_file
from mas.ctl.secrets.store import (
    build_resolver,
    default_secrets_dir,
    secret_store_kind,
    secrets_dir_from_workspace,
)
from mas.ctl.secrets.write import generate_file_secret, import_env_file, init_secrets_dir, write_file_secret
from mas.ctl.workspace.config import WorkspaceConfig
from mas.runtime.secrets import SecretError, SecretRefError
from mas.runtime.spec.yaml_errors import YamlLoadError, safe_yaml_load

_ENV_STORE_READ_ONLY = (
    "the env store reads MAS_SECRET_* variables; set the variable in the environment, or use --secret-store file"
)


def _store(ctx: click.Context) -> tuple[str, Path]:
    """The selected store kind and the file store directory."""
    obj, workspace = ctx.obj or {}, WorkspaceConfig.load()
    kind = secret_store_kind(workspace, override=obj.get("secret_store"))
    return kind, secrets_dir_from_workspace(workspace, override=obj.get("secrets_dir"))


def _writable_directory(ctx: click.Context) -> Path:
    """The file store directory a write subcommand writes to; the env store cannot be written."""
    kind, directory = _store(ctx)
    if kind != "file":
        raise click.ClickException(_ENV_STORE_READ_ONLY if kind == "env" else f"unknown secret store {kind!r}")
    return directory


@click.group("secrets")
def secrets_group() -> None:
    """File-store secrets. list prints names and presence only."""


@secrets_group.command("init")
@click.pass_context
def init_cmd(ctx: click.Context) -> None:
    """Create the secret store directory (see ``secrets.dir``) with mode 0700 and a ``.gitignore``."""
    try:
        click.echo(str(init_secrets_dir(_writable_directory(ctx))))
    except PermissionError as exc:
        raise click.ClickException(str(exc)) from None


def _read_value() -> bytes:
    """A hidden prompt with confirmation on a terminal; stdin otherwise (up to the store's cap). Never argv."""
    from mas.library.standard.plugins.secrets.file_store import DEFAULT_MAX_BYTES

    if sys.stdin.isatty():
        typed = click.prompt("Secret value", hide_input=True, confirmation_prompt=True, show_default=False)
        return str(typed).encode("utf-8")
    # Two more bytes than the cap: a value at the cap may still end in a CR LF that is stripped.
    payload = sys.stdin.buffer.read(DEFAULT_MAX_BYTES + 3)
    if len(payload) > DEFAULT_MAX_BYTES + 2:
        raise click.ClickException(f"the value is larger than {DEFAULT_MAX_BYTES} bytes")
    return payload[:-2] if payload.endswith(b"\r\n") else payload.removesuffix(b"\n")


# Anything after NAME (a value typed on the command line, an unknown option) is taken here and refused with a
# fixed message: Click's own "unexpected extra argument (...)" or "no such option" would print it back.
_REFUSE_EXTRA = {"allow_extra_args": True, "ignore_unknown_options": True}


@secrets_group.command("set", context_settings=_REFUSE_EXTRA)
@click.argument("name")
@click.option("--key", "secret_key", default="value", help="Keyed secret (default value).")
@click.pass_context
def set_cmd(ctx: click.Context, name: str, secret_key: str) -> None:
    """Write a secret from a hidden prompt or stdin. Never pass the value on the command line."""
    if ctx.args:
        raise click.UsageError("the value is read from stdin or a prompt, never from the command line")
    directory = _writable_directory(ctx)
    payload = _read_value()
    if not payload:
        raise click.ClickException("the value is empty")
    try:
        click.echo(str(write_file_secret(directory, name, payload, key=secret_key)))
    except (SecretError, SecretRefError, PermissionError) as exc:
        raise click.ClickException(str(exc)) from None


def _parse_params(items: tuple[str, ...]) -> dict[str, object]:
    """``KEY=VALUE`` items; the value is read as YAML, so ``bytes=32`` is the number 32."""
    params: dict[str, object] = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep or not key:
            raise click.ClickException("--param takes KEY=VALUE")
        if key in params:
            raise click.ClickException(f"--param {key} is given twice")
        try:
            params[key] = safe_yaml_load(raw, source=f"--param {key}")
        except YamlLoadError as exc:
            raise click.ClickException(str(exc)) from None
    return params


@secrets_group.command("generate")
@click.argument("names", nargs=-1, required=True)
@click.option("--type", "type_name", required=True, help="The secret_generator plugin, for example ed25519-seed.")
@click.option("--param", "params", multiple=True, metavar="KEY=VALUE", help="A parameter of the generator (repeat).")
@click.option(
    "--force", is_flag=True, help="Replace a secret that exists, a keyed one included (its old value is lost)."
)
@click.pass_context
def generate_cmd(
    ctx: click.Context, names: tuple[str, ...], type_name: str, params: tuple[str, ...], force: bool
) -> None:
    """Write what the generator plugin --type makes as each NAME. A secret that exists is kept unless --force.

    The workspace ``secrets.generate`` list does the same for a run: each entry is created when it is missing.
    """
    directory = _writable_directory(ctx)
    values = _parse_params(params)
    for name in names:
        try:
            status = generate_file_secret(directory, name, type_name, values, force=force)
        except (SecretError, SecretRefError, PermissionError) as exc:
            raise click.ClickException(str(exc)) from None
        click.echo(f"{name}  {status}")


@secrets_group.command("list")
@click.pass_context
def list_cmd(ctx: click.Context) -> None:
    """List secret names and keys in the file store, and whether each one reads. No values."""
    kind, directory = _store(ctx)
    if kind != "file":
        raise click.ClickException(f"the {kind} secret store cannot be listed")
    resolver = build_resolver(directory=directory, store=kind, workspace=WorkspaceConfig.load())
    refs = list_secret_refs(directory)
    if not refs:
        click.echo(f"no secrets in {directory}")
    for ref in refs:
        info = resolver.describe(ref)
        state = "present" if info.present else info.reason or "missing"
        click.echo(f"{ref.name}/{ref.key}  {state}")


@secrets_group.command("import-env")
@click.argument("env_file")
@click.pass_context
def import_env_cmd(ctx: click.Context, env_file: str) -> None:
    """Write one file-store secret per known variable of a dotenv file. Does not export to the process.

    Imports the provider key variables (for example OPENAI_API_KEY as secret openai) and
    MAS_SECRET_* names. Other variables are listed as skipped.
    """
    env_path = Path(env_file).expanduser()
    if not env_path.is_file():
        # Never repeat the argument: it may be a secret typed in the wrong place.
        raise click.ClickException("no such dotenv file")
    directory = _writable_directory(ctx)
    try:
        imported, skipped = import_env_file(env_path, directory)
    except (SecretError, SecretRefError, PermissionError) as exc:
        raise click.ClickException(str(exc)) from None
    for ref in imported or ["no secrets imported"]:
        click.echo(ref)
    for name in skipped:
        click.echo(f"skipped {name} (not a known secret variable)")


@secrets_group.command("migrate")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--write", is_flag=True, help="Rewrite the files (a .bak copy is kept). Without it, only report.")
@click.pass_context
def migrate_cmd(ctx: click.Context, files: tuple[str, ...], write: bool) -> None:
    """Rewrite removed ``*_env`` keys and ``env:`` strings into SecretRefs and plain values.

    Reports what it would change; with --write it rewrites each file and keeps a .bak copy. It never reads a
    variable: it prints the ``mas-ctl secrets set`` command for each secret, which you run yourself.
    """
    _kind, directory = _store(ctx)
    secrets: dict[str, str] = {}
    pending = 0
    for name in files:
        path = Path(name).expanduser()
        result = migrate_file(path, write=write)
        verb = "rewrote" if write else "would rewrite"
        click.echo(f"{path}: {verb} {result.changed} line(s)" if result.changed else f"{path}: nothing to change")
        for line in result.left:
            click.echo(f"  needs a person: {line}")
        pending += len(result.left)
        secrets.update(result.secrets)
        if path.name == "config.yaml" and make_secrets_explicit(
            path, default_secrets_dir(path.parent.resolve()), write=write
        ):
            click.echo(f"{path}: {'added' if write else 'would add'} the explicit secrets block")
    if secrets:
        click.echo(f"\nStore each secret once (file store: {directory}):")
        for secret, variable in sorted(secrets.items()):
            click.echo(f'  printf %s "${variable}" | mas-ctl secrets set {secret}')
    if pending:
        raise click.ClickException(f"{pending} line(s) need a person")
