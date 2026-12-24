#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl library — list, pull, update, outdated, show remote artifacts."""

from __future__ import annotations

import click
from mas.ctl.library.lock import lock_path, read_lock
from mas.runtime.catalog.ref import parse_ref

_infra = click.option("--infra-ref", "infra_ref", multiple=True, help="Infrastructure bundle ref (repeatable).")


@click.group("library")
def library_group() -> None:
    """Download, pin, and report remote skills and prompts."""


def _libraries(infra_refs: tuple[str, ...], offline: bool = False):
    from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs
    from mas.ctl.library.service import configs_from_infra
    from mas.ctl.workspace.config import UserConfig, WorkspaceConfig

    workspace = WorkspaceConfig.load()
    try:
        resolved = resolve_infra_refs(
            list(infra_refs) or list(workspace.effective_infra_refs),
            workspace=workspace,
            user=UserConfig.load(),
        )
    except InfraResolveError as exc:
        raise click.ClickException(str(exc)) from exc
    return configs_from_infra(resolved.artifact_libraries, offline=offline), workspace


def _config_named(configs, source: str):
    for config in configs:
        if config.id == source:
            return config
    raise click.ClickException(f"unknown artifact library {source!r}")


@library_group.command("ls")
@_infra
@click.option("--source", default="")
@click.option("--kind", default="skill", type=click.Choice(["skill", "prompt"]))
@click.option("--query", default="")
@click.option("--offline", is_flag=True)
def library_ls(infra_ref: tuple[str, ...], source: str, kind: str, query: str, offline: bool) -> None:
    """List artifacts a library offers."""
    from mas.ctl.library.listing import list_with_cache
    from mas.runtime.catalog.plugins import catalog_source

    configs, _workspace = _libraries(infra_ref, offline=offline)
    if source:
        configs = [_config_named(configs, source)]
    for config in configs:
        page = list_with_cache(
            config.id,
            kind,
            catalog_source(config),
            query=query or None,
            ttl_ms=config.refresh.cache_ttl_ms,
            cache_scope=config.refresh.cache_scope,
        )
        for entry in page.entries:
            click.echo(f"{config.id}\t{entry.name}\t{entry.latest}\t{entry.digest or '-'}")


@library_group.command("pull")
@_infra
@click.argument("refs", nargs=-1)
@click.option("--all", "pull_all", is_flag=True)
@click.option("--kind", default="skill", type=click.Choice(["skill", "prompt"]))
@click.option("--offline", is_flag=True)
def library_pull(infra_ref: tuple[str, ...], refs: tuple[str, ...], pull_all: bool, kind: str, offline: bool) -> None:
    """Download into the cache and write mas.lock.yaml."""
    from mas.ctl.library.service import lock_workspace_root, parse_kind_and_ref, record_lock, resolve_and_pull
    from mas.ctl.workspace.config import UserConfig

    configs, workspace = _libraries(infra_ref, offline=offline)
    cache_dir = UserConfig.load().cache_dir
    root = lock_workspace_root(workspace)
    targets = list(refs)
    if pull_all:
        from mas.ctl.library.listing import list_with_cache
        from mas.runtime.catalog.plugins import catalog_source

        for config in configs:
            page = list_with_cache(
                config.id,
                kind,
                catalog_source(config),
                ttl_ms=config.refresh.cache_ttl_ms,
                cache_scope=config.refresh.cache_scope,
            )
            targets.extend(f"@{config.id}/{entry.name}" for entry in page.entries)
    if not targets:
        raise click.ClickException("library pull needs REF... or --all")
    for raw in targets:
        k, source, name, selector = parse_kind_and_ref(raw, default_kind=kind)
        if not source:
            raise click.ClickException(f"{raw}: write @source/name")
        config = _config_named(configs, source)
        resolved, path = resolve_and_pull(config, k, name, selector, cache_dir=cache_dir)
        record_lock(root, config, resolved, selector)
        click.echo(f"{config.id}/{name}@{resolved.version} {resolved.digest} {path}")


@library_group.command("update")
@_infra
@click.argument("refs", nargs=-1)
@click.option("--dry-run", is_flag=True)
def library_update(infra_ref: tuple[str, ...], refs: tuple[str, ...], dry_run: bool) -> None:
    """Re-resolve latest/ranges, show a diff, rewrite the lock."""
    from mas.ctl.library.service import lock_workspace_root, record_lock, resolve_and_pull
    from mas.ctl.workspace.config import UserConfig

    configs, workspace = _libraries(infra_ref)
    root = lock_workspace_root(workspace)
    lock = read_lock(lock_path(root))
    cache_dir = UserConfig.load().cache_dir
    rows = lock.artifacts
    if refs:
        wanted = {parse_ref(r).raw for r in refs}
        rows = [item for item in rows if f"@{item.source}/{item.name}" in wanted or item.name in wanted]
    for item in rows:
        config = _config_named(configs, item.source)
        resolved, _path = resolve_and_pull(config, item.kind, item.name, item.selector, cache_dir=cache_dir)
        if resolved.digest != item.digest:
            click.echo(f"{item.name}: {item.version} {item.digest} -> {resolved.version} {resolved.digest}")
        else:
            click.echo(f"{item.name}: unchanged {resolved.digest}")
        if not dry_run:
            record_lock(root, config, resolved, item.selector)


@library_group.command("outdated")
@_infra
def library_outdated(infra_ref: tuple[str, ...]) -> None:
    """Exit 1 when upstream moved (cheap changed())."""
    from mas.ctl.library.service import lock_workspace_root
    from mas.runtime.catalog.plugins import catalog_source
    from mas.runtime.catalog.selector import Selector

    configs, workspace = _libraries(infra_ref)
    lock = read_lock(lock_path(lock_workspace_root(workspace)))
    stale = 0
    for item in lock.artifacts:
        config = _config_named(configs, item.source)
        source = catalog_source(config)
        resolved = source.resolve(item.kind, item.name, Selector.parse(item.selector))
        if source.changed(resolved) or resolved.digest != item.digest:
            click.echo(f"{item.name}: updated-upstream")
            stale += 1
    if stale:
        raise SystemExit(1)


@library_group.command("show")
@_infra
@click.argument("ref")
def library_show(infra_ref: tuple[str, ...], ref: str) -> None:
    """Print metadata, files, digest, and trust flags."""
    from mas.ctl.library.service import parse_kind_and_ref
    from mas.runtime.catalog.plugins import catalog_source
    from mas.runtime.catalog.selector import Selector

    configs, _workspace = _libraries(infra_ref)
    kind, source, name, selector = parse_kind_and_ref(ref)
    if not source:
        raise click.ClickException(f"{ref}: write @source/name")
    config = _config_named(configs, source)
    resolved = catalog_source(config).resolve(kind, name, Selector.parse(selector))
    click.echo(f"name: {resolved.name}")
    click.echo(f"kind: {resolved.kind}")
    click.echo(f"version: {resolved.version}")
    click.echo(f"digest: {resolved.digest}")
    click.echo(f"trust: {resolved.trust.level.value} ({resolved.trust.evidence})")
    for item in resolved.files:
        click.echo(f"  {item.path} {item.size} {item.digest}")
