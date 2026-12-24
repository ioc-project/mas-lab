#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl validate — JSON Schema validation for all manifest kinds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
from mas.ctl.validate import validate_file, validate_tree, validation_enabled
from mas.runtime.spec.yaml_errors import YamlLoadError, safe_yaml_load


@click.command("validate")
@click.argument("paths", nargs=-1, type=click.Path(exists=True))
@click.option("--kind", "-k", default=None, help="Force manifest kind")
@click.option(
    "--strict/--no-strict",
    default=True,
    help="Treat schema violations as errors (default strict)",
)
@click.option("--no-validate", is_flag=True, help="Skip validation (print ok and exit 0)")
@click.option(
    "--resolve-refs/--no-resolve-refs",
    default=True,
    help="Check referenced files exist on disk (default on)",
)
@click.option("-o", "--overlay", "overlays", multiple=True, type=click.STRING)
@click.option("--check-updates", is_flag=True, help="Ask remote libraries whether a locked skill moved.")
@click.option("--offline", is_flag=True, help="Do not contact remote libraries; use the cache and lock.")
@click.option("--infra-ref", "infra_refs", multiple=True, help="Infrastructure bundle ref (repeatable).")
def validate_cmd(
    paths: tuple[str, ...],
    kind: str | None,
    strict: bool,
    no_validate: bool,
    resolve_refs: bool,
    overlays: tuple[str, ...],
    check_updates: bool,
    offline: bool,
    infra_refs: tuple[str, ...],
) -> None:
    """Validate YAML manifests against docs/schemas (v1 + v2 kinds)."""
    if no_validate or not validation_enabled():
        click.echo("validation skipped")
        return

    if not paths:
        click.echo("usage: mas-ctl validate <file-or-dir>...", err=True)
        raise SystemExit(1)

    from mas.ctl.compile import CompileError, compile_manifest
    from mas.ctl.session.flavour_control import is_control_document
    from mas.ctl.validate import validate_data

    failed = 0
    for raw in paths:
        path = Path(raw)
        if path.is_file():
            if overlays and path.suffix in (".yaml", ".yml"):
                from mas.ctl.paths import resolve_overlay_path

                ov_paths = [resolve_overlay_path(ov, orig_cwd=Path.cwd(), manifest_dir=path.parent) for ov in overlays]
                overlays_ok = True
                for ov_path in ov_paths:
                    ov_raw = _load(ov_path)
                    is_control = is_control_document(ov_raw)
                    ov_result = validate_data(
                        ov_raw,
                        source=str(ov_path),
                        kind="control" if is_control else "overlay",
                        strict=strict,
                        base_dir=ov_path.parent,
                        resolve_refs=resolve_refs,
                    )
                    _print_result(ov_result)
                    if not ov_result.ok:
                        failed += 1
                        overlays_ok = False
                if not overlays_ok:
                    continue
                # The manifest and its overlays go through the compile a run uses; the result is what is checked.
                try:
                    compiled = compile_manifest(path, ov_paths, validate=False, fill_defaults=False)
                except (CompileError, ValueError) as exc:
                    click.echo(f"FAIL  {path}  kind={kind or 'compile'}\n  [error] {exc}")
                    failed += 1
                    continue
                data = compiled.agent or compiled.mas or compiled.document
                result = validate_data(
                    data,
                    source=str(path),
                    kind=kind or compiled.kind.lower(),
                    strict=strict,
                    base_dir=path.parent,
                    resolve_refs=resolve_refs,
                )
            else:
                result = validate_file(path, kind=kind, strict=strict, resolve_refs=resolve_refs)
            _print_result(result)
            if not result.ok:
                failed += 1
            continue
        for result in validate_tree(path, strict=strict, resolve_refs=resolve_refs):
            _print_result(result)
            if not result.ok:
                failed += 1

    if _hooks_unfit(paths):
        failed += 1
    if _members_unresolved(paths):
        failed += 1
    if _library_failed(paths, check_updates=check_updates, offline=offline, strict=strict, infra_refs=infra_refs):
        failed += 1
    raise SystemExit(1 if failed else 0)


def _library_failed(
    paths: tuple[str, ...],
    *,
    check_updates: bool,
    offline: bool,
    strict: bool,
    infra_refs: tuple[str, ...],
) -> bool:
    from mas.ctl.library.validate import is_error, report_states, skill_texts
    from mas.ctl.workspace.config import WorkspaceConfig

    refs: list[str] = []
    for raw in paths:
        path = Path(raw)
        files = [path] if path.is_file() else sorted([*path.rglob("*.yaml"), *path.rglob("*.yml")])
        for file in files:
            try:
                loaded = safe_yaml_load(file.read_text(encoding="utf-8"))
            except (OSError, YamlLoadError):
                continue
            if isinstance(loaded, dict):
                refs.extend(skill_texts(loaded))
    if not refs:
        return False
    from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs
    from mas.ctl.library.service import configs_from_infra, lock_workspace_root

    workspace = WorkspaceConfig.load()
    try:
        resolved = resolve_infra_refs(
            list(infra_refs) or list(workspace.effective_infra_refs),
            workspace=workspace,
        )
        configs = configs_from_infra(resolved.artifact_libraries, offline=offline)
    except (InfraResolveError, Exception):
        configs = []
    states = report_states(
        refs=refs,
        configs=configs,
        workspace=lock_workspace_root(workspace),
        check_updates=check_updates,
        offline=offline,
        strict=strict,
    )
    bad = False
    for state in states:
        level = "error" if is_error(state, strict=strict) else "warning"
        click.echo(f"  [{level}] library {state.ref}: {state.state} {state.detail}".rstrip())
        if level == "error":
            bad = True
    return bad


def _hooks_unfit(paths: tuple[str, ...]) -> bool:
    """Ask each lifecycle hook of the infra whether it fits each MAS file (every enabled row, no Flavour here)."""
    import dataclasses

    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import WorkspaceConfig

    mases: list[tuple[Path, dict]] = []
    for raw in paths:
        path = Path(raw)
        files = [path] if path.is_file() else sorted([*path.rglob("*.yaml"), *path.rglob("*.yml")])
        for file in files:
            try:
                loaded = safe_yaml_load(file.read_text(encoding="utf-8"))
            except (OSError, YamlLoadError):
                continue
            if isinstance(loaded, dict) and str(loaded.get("kind") or "").lower() == "mas":
                mases.append((file, loaded))
    if not mases:
        return False
    workspace = WorkspaceConfig.load()
    try:
        resolved = resolve_infra_refs(list(workspace.effective_infra_refs), workspace=workspace)
    except Exception:
        return False
    rows = [dict(row) for row in resolved.hooks.values() if row.get("enabled", True)]
    if not rows:
        return False
    from mas.ctl.validate.lifecycle_hook import collect_hook_fit_issues

    resolved = dataclasses.replace(resolved, active_hooks=rows)
    bad = False
    for file, mas in mases:
        for issue in collect_hook_fit_issues(mas, resolved):
            click.echo(f"  [error] {file}: {issue.message}")
            bad = True
    return bad


def _members_unresolved(paths: tuple[str, ...]) -> bool:
    """Check each MAS file's agency entries: each `endpoint:` must name an infra Application row."""
    from mas.ctl.compile import CompileError, member_sources
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import WorkspaceConfig

    bad, resolved = False, None
    for raw in paths:
        path = Path(raw)
        for file in [path] if path.is_file() else sorted([*path.rglob("*.yaml"), *path.rglob("*.yml")]):
            try:
                mas = safe_yaml_load(file.read_text(encoding="utf-8"))
            except (OSError, YamlLoadError):
                continue
            if not isinstance(mas, dict) or str(mas.get("kind") or "").lower() != "mas":
                continue
            if resolved is None:
                workspace = WorkspaceConfig.load()
                try:
                    resolved = resolve_infra_refs(list(workspace.effective_infra_refs), workspace=workspace)
                except Exception:
                    return False
            try:
                member_sources(mas, resolved, None)
            except CompileError as exc:
                click.echo(f"  [error] {file}: {exc}")
                bad = True
    return bad


def _load(path: Path) -> Any:
    try:
        return safe_yaml_load(path.read_text(encoding="utf-8"), source=str(path))
    except YamlLoadError as exc:
        raise click.ClickException(str(exc)) from None


def _print_result(result: Any) -> None:
    status = "OK" if result.ok else "FAIL"
    click.echo(f"{status}  {result.source}  kind={result.kind}")
    for issue in result.issues:
        loc = f" @ {issue.path}" if issue.path else ""
        click.echo(f"  [{issue.level}]{loc} {issue.message}")


@click.command("schemas")
def schemas_cmd() -> None:
    """List registered schema kinds."""
    from mas.ctl.validate.schemas import list_schema_kinds, schema_root

    click.echo(f"schema root: {schema_root()}")
    for k in list_schema_kinds():
        click.echo(f"  {k}")
