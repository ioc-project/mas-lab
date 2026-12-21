#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab benchmark pipeline`` subcommands."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click


def _token_of(path: Path) -> str:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise click.ClickException(f"token file {path} is empty")
    return text


@click.group("pipeline")
def pipeline_group() -> None:
    """Run a declarative post-processing pipeline (normalize, graph export, plot, …)."""


@pipeline_group.command("run")
@click.argument("config", type=Path, metavar="PIPELINE_YAML")
@click.option(
    "--only", multiple=True, metavar="STEP", help="Run only these steps (dependencies included automatically)."
)
@click.option("--force", multiple=True, metavar="STEP", help="Force-rerun these steps (ignore cache).")
@click.option(
    "--var",
    "template_vars",
    multiple=True,
    metavar="KEY=VALUE",
    help="Template variable(s) used in step config (e.g. --var events_jsonl=/path/events.jsonl).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Propagate dry_run=True to every step: execute each step but skip real I/O.",
)
@click.option(
    "--parallel/--no-parallel",
    default=True,
    help="Run independent steps concurrently (cap max_active). "
    "Default on. Pass --no-parallel to serialize for debugging. "
    "Incremental fork consumers fold records as they arrive.",
)
@click.option("-o", "--output-dir", type=Path, default=None, help="Override the pipeline's base output directory.")
@click.option(
    "--stream-port",
    type=int,
    default=None,
    help="Serve the run's telemetry channel (mas-stream/1 WebSocket) on this port while the pipeline runs; "
    "0 picks one. "
    "Another process reads it with `mas-lab benchmark pipeline stream`.",
)
@click.option("--stream-host", default="127.0.0.1", show_default=True, help="Interface the stream is served on.")
@click.option(
    "--stream-token-file",
    type=Path,
    default=None,
    help="File holding the token a reader must present (required when --stream-host is not loopback).",
)
@click.option("--stream-cert", type=Path, default=None, help="TLS certificate for the stream (with --stream-key).")
@click.option("--stream-key", type=Path, default=None, help="TLS private key for the stream.")
def pipeline_run_cmd(
    config: Path,
    only: tuple,
    force: tuple,
    template_vars: tuple,
    dry_run: bool,
    parallel: bool,
    output_dir: Path | None,
    stream_port: int | None,
    stream_host: str,
    stream_token_file: Path | None,
    stream_cert: Path | None,
    stream_key: Path | None,
) -> None:
    """Execute a declarative pipeline YAML."""
    import logging

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    from mas.lab.benchmark.pipeline import Pipeline, PipelineExecutor
    from mas.lab.benchmark.pipeline.channel import install_channel
    from mas.lab.benchmark.pipeline.cli import _load_lab_custom_steps

    _load_lab_custom_steps(config.resolve())
    try:
        install_channel()
    except Exception:
        logging.getLogger(__name__).debug("stream channel not installed", exc_info=True)

    parsed_template_vars = {}
    for raw in template_vars:
        if "=" not in raw:
            raise SystemExit(f"Invalid --var format: {raw!r}. Expected KEY=VALUE.")
        key, value = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"Invalid --var key in: {raw!r}")
        parsed_template_vars[key] = value

    pipeline = Pipeline.from_yaml(config)
    executor = PipelineExecutor(pipeline, output_dir=output_dir)

    async def _run():
        def run():
            return executor.run(
                steps=list(only) or None,
                force_rerun=list(force) or None,
                dry_run=dry_run,
                parallel=parallel,
                template_vars=parsed_template_vars,
            )

        if stream_port is None:
            return await run()
        from mas.lab.benchmark.pipeline.channel import get_channel
        from mas.lab.benchmark.pipeline.ws import serving

        channel = get_channel()
        if channel is None:
            raise click.ClickException("no telemetry channel is installed, nothing to serve")
        token = _token_of(stream_token_file) if stream_token_file else ""
        try:
            async with serving(
                channel, host=stream_host, port=stream_port, token=token, cert=stream_cert, key=stream_key
            ) as endpoint:
                click.echo(f"telemetry stream (mas-stream/1) on {endpoint}", err=True)
                return await run()
        except RuntimeError as exc:
            raise click.ClickException(str(exc)) from exc

    result = asyncio.run(_run())
    print(result.summary())
    raise SystemExit(0 if result.success else 1)


@pipeline_group.command("stream")
@click.argument("host")
@click.argument("port", type=int)
@click.argument("stream_id")
@click.option("--token-file", type=Path, default=None, help="File holding the token the serving run asks for.")
@click.option("--ca-file", type=Path, default=None, help="CA certificate; reads over TLS (wss) when given.")
@click.option("--from-offset", type=int, default=0, show_default=True, help="Resume after this many frames.")
@click.option("--max-frames", type=int, default=None, help="Stop after this many frames.")
@click.option("--idle-timeout", type=float, default=5.0, show_default=True, help="Stop after this many silent seconds.")
def pipeline_stream_cmd(
    host: str,
    port: int,
    stream_id: str,
    token_file: Path | None,
    ca_file: Path | None,
    from_offset: int,
    max_frames: int | None,
    idle_timeout: float,
) -> None:
    """Read a run's telemetry stream from a `pipeline run --stream-port` in another process, one JSON frame a line."""
    import json
    import ssl

    from mas.lab.benchmark.pipeline.ws import consume_stream

    context = ssl.create_default_context(cafile=str(ca_file)) if ca_file else None
    token = _token_of(token_file) if token_file else ""
    try:
        frames = asyncio.run(
            consume_stream(
                host,
                port,
                stream_id,
                token=token,
                from_offset=from_offset,
                ssl_context=context,
                max_frames=max_frames,
                idle_timeout=idle_timeout,
            )
        )
    except PermissionError as exc:
        raise click.ClickException(f"the stream refused the token: {exc}") from exc
    for frame in frames:
        click.echo(json.dumps(frame.as_dict(), default=str))


@pipeline_group.command("plan")
@click.argument("config", type=Path, metavar="PIPELINE_YAML")
@click.option("--only", multiple=True, metavar="STEP")
@click.option("--force", multiple=True, metavar="STEP")
@click.option("-v", "--verbose", is_flag=True, default=False)
def pipeline_plan_cmd(config: Path, only: tuple, force: tuple, verbose: bool) -> None:
    """Show the execution plan without running any steps."""
    from mas.lab.benchmark.pipeline import Pipeline, PipelineExecutor
    from mas.lab.benchmark.pipeline.cli import _load_lab_custom_steps

    _load_lab_custom_steps(config.resolve())

    pipeline = Pipeline.from_yaml(config)
    executor = PipelineExecutor(pipeline)
    plan = executor.plan(steps=list(only) or None, force_rerun=list(force) or None)
    print(plan.summary())
    if verbose:
        for i, name in enumerate(plan.execution_order, 1):
            step = pipeline.get_step(name)
            status = "RERUN" if name in plan.steps_to_rerun else "CACHED"
            deps = ", ".join(step.depends_on) if step.depends_on else "none"
            print(f"  {i}. [{status}] {name}  deps: {deps}")


@pipeline_group.command("show")
@click.argument("config", type=Path, metavar="PIPELINE_YAML")
@click.option("-v", "--verbose", is_flag=True, default=False)
def pipeline_show_cmd(config: Path, verbose: bool) -> None:
    """Show the pipeline structure (steps and dependencies)."""
    from mas.lab.benchmark.pipeline import Pipeline
    from mas.lab.benchmark.pipeline.cli import _load_lab_custom_steps

    _load_lab_custom_steps(config.resolve())

    pipeline = Pipeline.from_yaml(config)
    print(f"Pipeline: {pipeline.config.name} v{pipeline.config.version}")
    if pipeline.config.description:
        print(f"Description: {pipeline.config.description}")
    print()
    for i, step in enumerate(pipeline.steps, 1):
        deps = ", ".join(step.depends_on) if step.depends_on else "none"
        print(f"  {i}. {step.name}  type={step.type}  deps=[{deps}]")
        if verbose:
            print(f"     config: {step.config}")


@pipeline_group.command("validate")
@click.argument("config", type=Path, metavar="PIPELINE_YAML")
def pipeline_validate_cmd(config: Path) -> None:
    """Validate a pipeline YAML (checks steps, deps, and types)."""
    from mas.lab.benchmark.pipeline import Pipeline
    from mas.lab.benchmark.pipeline.cli import _load_lab_custom_steps

    _load_lab_custom_steps(config.resolve())

    try:
        pipeline = Pipeline.from_yaml(config)
        print(f"✓ Pipeline valid: {pipeline.config.name}  ({len(pipeline.steps)} steps)")
    except Exception as exc:
        print(f"✗ Validation failed: {exc}")
        raise SystemExit(1)  # noqa: B904
