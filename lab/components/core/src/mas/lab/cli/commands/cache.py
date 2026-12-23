#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab cache``: inspect, clear and seed call caches (``llm_cache`` / ``tool_cache`` stores)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import click


def _store(location: Path):
    from mas.library.standard.lib.call_cache import open_cache_store

    return open_cache_store(location)


LLM_NAME = "llm"


def _entry_name(entry) -> str:
    """A tool entry is named after its tool, an LLM entry after its model.

    An LLM entry recorded before the model was stored (or a bare string) is named ``llm``.
    """
    from mas.library.standard.lib.llm.cache import entry_model

    material = entry.material if isinstance(entry.material, dict) else {}
    return str(material.get("tool") or entry_model(entry.value) or LLM_NAME)


@click.group("cache")
def cache_group() -> None:
    """Call caches: list, clear and import entries (``llm import``, ``tool import``).

    STORE is an ``llm_cache`` / ``tool_cache`` store: a ``cache_dir``
    directory (one file per entry) or a ``cache_path`` JSON file.
    """


@cache_group.command("list")
@click.argument("store", type=click.Path(path_type=Path, exists=True))
@click.option("--name", "names", multiple=True, help="Only entries of this name: a tool or a model (repeatable).")
@click.option("--keys", is_flag=True, default=False, help="Print one line per entry instead of counts.")
def list_cmd(store: Path, names: tuple[str, ...], keys: bool) -> None:
    """Count entries per name (a tool, or a model), or list them with --keys."""
    counts: Counter = Counter()
    for entry in _store(store).entries():
        name = _entry_name(entry)
        if names and name not in names:
            continue
        if keys:
            click.echo(f"{entry.key}\t{name}\t{entry.layer or '-'}")
        counts[name] += 1
    if not keys:
        for name, n in sorted(counts.items()):
            click.echo(f"{name}\t{n}")
        click.echo(f"{sum(counts.values())} entr{'y' if sum(counts.values()) == 1 else 'ies'}")


@cache_group.command("clear")
@click.argument("store", type=click.Path(path_type=Path, exists=True))
@click.option("--name", "names", multiple=True, help="Only entries of this name: a tool or a model (repeatable).")
@click.option("--all", "all_entries", is_flag=True, default=False, help="Every entry.")
@click.option("--dry-run", is_flag=True, default=False, help="Count what would be removed.")
def clear_cmd(store: Path, names: tuple[str, ...], all_entries: bool, dry_run: bool) -> None:
    """Remove entries by name (--name) or all of them (--all)."""
    if not names and not all_entries:
        raise click.UsageError("pass --name NAME (repeatable) or --all")
    cache = _store(store)
    selected = [e for e in cache.entries() if all_entries or _entry_name(e) in names]
    for entry in selected:
        if not dry_run:
            cache.delete(entry.key)
    verb = "would remove" if dry_run else "removed"
    click.echo(f"{verb} {len(selected)} entr{'y' if len(selected) == 1 else 'ies'}")


@cache_group.group("tool")
def tool_group() -> None:
    """Tool-call cache helpers."""


@cache_group.group("llm")
def llm_group() -> None:
    """LLM-call cache helpers."""


@llm_group.command("import")
@click.argument("source", type=click.Path(path_type=Path, exists=True))
@click.option(
    "--cache-path",
    type=click.Path(path_type=Path),
    required=True,
    help="llm_cache JSON file to seed (the layer's params.cache_path).",
)
@click.option("--name", "names", multiple=True, help="Only calls to this model (repeatable).")
@click.option("--dry-run", is_flag=True, default=False, help="Report without writing.")
def llm_import_cmd(source: Path, cache_path: Path, names: tuple[str, ...], dry_run: bool) -> None:
    """Seed an LLM cache from the traces under SOURCE (a results tree or a trace dir)."""
    from mas.library.standard.lib.llm_cache_import import import_llm_traces

    report = import_llm_traces(source.resolve(), cache_path=cache_path.resolve(), models=names or None, dry_run=dry_run)
    click.echo("name\toutcome\tcount")
    for line in report.lines():
        click.echo(line)
    noun = "entry" if report.imported == 1 else "entries"
    click.echo(f"{'would import' if dry_run else 'imported'} {report.imported} {noun}")


@tool_group.command("import")
@click.argument("source", type=click.Path(path_type=Path, exists=True))
@click.option(
    "--cache-dir",
    type=click.Path(path_type=Path),
    required=True,
    help="tool_cache directory to seed (the middleware's params.cache_dir).",
)
@click.option(
    "--agent",
    "agents",
    multiple=True,
    type=click.Path(path_type=Path, exists=True),
    required=True,
    help="Agent manifest whose spec.tools are instantiated for the hooks (repeatable).",
)
@click.option(
    "--overlay",
    "overlays",
    multiple=True,
    type=click.Path(path_type=Path, exists=True),
    help="Agent overlay applied before instantiating tools (repeatable), as in the run.",
)
@click.option("--name", "names", multiple=True, help="Only this tool (repeatable).")
@click.option(
    "--uncacheable-pattern",
    "patterns",
    multiple=True,
    help="Regex; matching results are skipped (as params.uncacheable_patterns).",
)
@click.option(
    "--assume-version",
    "assume",
    multiple=True,
    metavar="TOOL=VERSION",
    help="Treat TOOL's calls that record no version (older traces) as cache_version VERSION.",
)
@click.option("--dry-run", is_flag=True, default=False, help="Report without writing.")
def tool_import_cmd(
    source: Path,
    cache_dir: Path,
    agents: tuple[Path, ...],
    overlays: tuple[Path, ...],
    names: tuple[str, ...],
    patterns: tuple[str, ...],
    assume: tuple[str, ...],
    dry_run: bool,
) -> None:
    """Seed a tool cache from the traces under SOURCE (a results tree or a trace dir)."""
    from mas.library.standard.lib.tool_cache_import import hooks_from_manifests, import_tool_traces

    versions: dict[str, str] = {}
    for item in assume:
        tool, sep, version = item.partition("=")
        if not sep or not tool.strip() or not version.strip():
            raise click.BadParameter(f"expected TOOL=VERSION, got {item!r}", param_hint="--assume-version")
        versions[tool.strip()] = version.strip()
    hooks, entries = hooks_from_manifests(agents, overlays=overlays)
    report = import_tool_traces(
        source.resolve(),
        cache_dir=cache_dir.resolve(),
        hooks=hooks,
        tools=names or None,
        spec_entries=entries,
        uncacheable_patterns=patterns,
        assume_versions=versions,
        dry_run=dry_run,
    )
    click.echo("tool\toutcome\tcount")
    for line in report.lines():
        click.echo(line)
    noun = "entry" if report.imported == 1 else "entries"
    click.echo(f"{'would import' if dry_run else 'imported'} {report.imported} {noun}")


@tool_group.command("hits")
@click.argument("run_dir", type=click.Path(path_type=Path, exists=True))
@click.option("--cache-dir", type=click.Path(path_type=Path), required=True, help="tool_cache directory.")
@click.option(
    "--agent",
    "agents",
    multiple=True,
    type=click.Path(path_type=Path, exists=True),
    required=True,
    help="Agent manifest whose spec.tools are instantiated for the hooks (repeatable).",
)
@click.option(
    "--overlay",
    "overlays",
    multiple=True,
    type=click.Path(path_type=Path, exists=True),
    help="Agent overlay applied before instantiating tools (repeatable).",
)
def tool_hits_cmd(run_dir: Path, cache_dir: Path, agents: tuple[Path, ...], overlays: tuple[Path, ...]) -> None:
    """List RUN_DIR's tool calls that have a cache entry, with the stored original duration."""
    from mas.library.standard.lib.tool_cache_import import cached_calls_in_run, hooks_from_manifests

    hooks, entries = hooks_from_manifests(agents, overlays=overlays)
    rows = cached_calls_in_run(run_dir.resolve(), cache_dir=cache_dir.resolve(), hooks=hooks, spec_entries=entries)
    click.echo("trace\tcall_id\ttool\ttrace_ms\tcached_original_ms")
    for row in rows:
        click.echo(
            f"{row['trace']}\t{row['call_id']}\t{row['tool']}\t{row['trace_elapsed_ms']}\t{row['cached_elapsed_ms']}"
        )
    click.echo(f"{len(rows)} cached call(s)")
