#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl compile — emit resolved Agent/MAS YAML after overlays + defaults."""

from __future__ import annotations

from pathlib import Path

import click
from mas.ctl.cli.bind_flags import control_option
from mas.ctl.cli.help_text import COMPILE_EPILOG
from mas.ctl.compile import (
    CompileError,
    compile_manifest,
    compiled_documents,
    dump_yaml,
    render_header,
    resolve_layout,
    write_compiled,
)
from mas.ctl.paths import manifest_cwd
from mas.ctl.session.flavour import FlavourError, flavour_argument, resolve_session_flavour
from mas.ctl.session.flavour_control import ControlError, apply_session_overlays


@click.command("compile", epilog=COMPILE_EPILOG)
@click.argument("manifest")
@click.option("-o", "--overlay", "overlays", multiple=True, type=click.Path())
@control_option
@click.option(
    "--flavour",
    default=None,
    help="Flavour: bundled name local, prod or prod-hardened, or a Flavour YAML path. Omitted: local.",
)
@click.option(
    "--override",
    "overrides",
    multiple=True,
    metavar="PATH=VALUE",
    help="Schema-validated overlay override (repeatable; applied last).",
)
@click.option(
    "--output",
    "--out",
    "-O",
    "output_path",
    default=None,
    type=click.Path(),
    help="Directory (tree layout) or YAML file (bundle / single agent). For a team policy: the folder the compiled "
    "files go to (default: NAME.compiled beside the policy).",
)
@click.option(
    "--check",
    "check_only",
    is_flag=True,
    help="Team policy only: write nothing, exit 1 when the compiled files on disk are not what the policy gives.",
)
@click.option(
    "--layout",
    type=click.Choice(["auto", "tree", "bundle"], case_sensitive=False),
    default="auto",
    show_default=True,
    help="tree = folder of manifests; bundle = one YAML (MAS agents inlined).",
)
@click.option("--no-defaults", is_flag=True, help="Do not fill omitted runtime defaults")
@click.option(
    "--kind",
    "schema_kind",
    default=None,
    help="Explicit registered schema for documents without a kind (e.g. config).",
)
@click.option("--no-validate", is_flag=True, help="Skip schema validation")
@click.option("--no-header", is_flag=True, help="Omit the generated-by comment header")
def compile_cmd(
    manifest: str,
    overlays: tuple[str, ...],
    controls: tuple[str, ...],
    flavour: str | None,
    overrides: tuple[str, ...],
    output_path: str | None,
    layout: str,
    no_defaults: bool,
    no_validate: bool,
    no_header: bool,
    check_only: bool,
    schema_kind: str | None = None,
) -> None:
    """Patch any registered manifest; resolve overlays and defaults for Agent/MAS.

    Unlike ``compose`` (EffectiveBind + placement), this dumps the YAML dict
    the runtime holds after overlay merge. Default ``--layout auto`` writes a
    single file (or stdout) for one agent / ``--layout bundle``, and a folder
    of ``mas.yaml`` + ``agents/`` when ``--output`` is a directory.

    A team policy (``schema: team-policy/v1``: who may delegate or send to whom, the budget slice of each
    delegation, ordered and approved steps) is compiled instead to the ``machine/v1`` tables, ``carries:`` and
    ``communication.peers`` of every agent, byte for byte the same each time; ``--check`` says whether the files
    on disk are up to date.
    """
    from mas.ctl import compile_policy

    document = compile_policy.team_policy(Path(manifest).expanduser())
    if document is not None:
        _compile_team_policy(
            Path(manifest).expanduser(),
            document,
            output_path,
            check_only,
            [
                flag
                for flag, given in (
                    ("-o/--overlay", overlays),
                    ("--control", controls),
                    ("--flavour", flavour),
                    ("--override", overrides),
                    ("--layout", layout != "auto"),
                    ("--no-defaults", no_defaults),
                    ("--no-validate", no_validate),
                    ("--no-header", no_header),
                    ("--kind", schema_kind),
                )
                if given
            ],
        )
        return
    if check_only:
        raise click.UsageError("--check is for a team policy (a file with `schema: team-policy/v1`)")
    flavour = flavour_argument(flavour)
    try:
        with manifest_cwd(manifest, overlay_paths=overlays) as session:
            search_dirs = (
                [session.original_cwd, session.manifest_dir] if session.manifest_dir else [session.original_cwd]
            )
            flavour_spec = resolve_session_flavour(
                flavour,
                overrides=overrides,
                controls=controls,
                search_dirs=search_dirs,
            )
            apply_session_overlays(flavour_spec, session.overlays)
            compiled = compile_manifest(
                session.manifest,
                list(session.overlays),
                overrides=overrides,
                fill_defaults=not no_defaults,
                wire=not no_defaults,
                validate=not no_validate,
                schema_kind=schema_kind,
                flavour_spec=flavour_spec,
            )
            dest = Path(output_path).expanduser() if output_path else None
            if dest is not None and not dest.is_absolute():
                dest = (session.original_cwd / dest).resolve()
            resolved = resolve_layout(dest, layout)
            if dest is None:
                docs = compiled_documents(compiled, resolved, dest)
                text = dump_yaml(next(iter(docs.values())))
                if not no_header:
                    text = render_header(compiled) + text
                click.echo(text, nl=not text.endswith("\n"))
                return
            written = write_compiled(
                compiled,
                output=dest,
                layout=resolved,
                header=not no_header,
            )
    except (CompileError, ControlError, FileNotFoundError, FlavourError, ValueError) as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(1) from exc

    for path in written:
        click.echo(f"Wrote {path}", err=True)


def _compile_team_policy(
    policy: Path, document: dict, output_path: str | None, check_only: bool, unused: list[str]
) -> None:
    from mas.ctl import compile_policy

    if unused:
        raise click.UsageError(f"{', '.join(unused)} do not apply to a team policy")
    folder = Path(output_path).expanduser() if output_path else compile_policy.default_folder(policy)
    try:
        files = compile_policy.files_of(document)
        if check_only:
            behind = compile_policy.check(folder, files)
            if behind:
                click.echo("\n".join(behind), err=True)
                click.echo(f"{folder} is not up to date: run `mas-ctl compile {policy}` again", err=True)
                raise SystemExit(1)
            click.echo(f"{folder} is up to date ({len(files)} files)", err=True)
            return
        written = compile_policy.write(folder, files)
    except ValueError as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(1) from exc
    click.echo(f"Compiled {policy.name} to {len(written)} files in {folder}", err=True)
