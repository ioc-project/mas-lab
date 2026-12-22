#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""mas-ctl verify — what the plugins of a spec guarantee, or, with ``--plugin``, one plugin against its invariants."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import click

_EPILOG = (
    "verify SPEC reads the certificates of the plugins the spec names. By default only violations (by severity, with "
    "class, tier and statement) and totals are shown; --details adds the messages, --trace names the command that "
    "prints the failing traces, --verbose lists every guarantee.\n\n"
    "verify --plugin NAME checks a registered plugin against every contract it implements (--kind narrows it, --only "
    "narrows to invariants); verify --plugin KIND TARGET checks one plugin (a registered name, module:Class or "
    "file.py:Class) against the one contract KIND. Either exits 1 when an invariant fails; --certify keeps the result "
    "as the plugin's certificate (it needs one KIND). (mas-ctl validate checks that a file is well-formed against the "
    "schemas.)"
)


@click.command("verify", epilog=_EPILOG)
@click.argument("target", required=False)
@click.option(
    "--plugin",
    "kind",
    default=None,
    metavar="KIND_OR_NAME",
    help="Check one plugin instead of a spec. With a NAME alone (--plugin confined): every contract the plugin "
    "implements; --kind narrows it. With --plugin KIND TARGET: that one contract, as before.",
)
@click.option(
    "--kind",
    "kinds",
    multiple=True,
    help="With --plugin NAME: only this contract (repeatable), for a plugin that implements several.",
)
@click.option("-o", "--overlay", "overlays", multiple=True, type=click.Path(exists=True, path_type=Path))
@click.option("--run", is_flag=True, help="Check the plugins that have no valid certificate, and keep theirs.")
@click.option(
    "--strict", is_flag=True, help="Also fail when a plugin is not known to hold (no certificate or contract)."
)
@click.option(
    "--complete", is_flag=True, help="Also exit 1 when a property of a plugin or of the spec is not guaranteed (a gap)."
)
@click.option(
    "--require",
    "require",
    multiple=True,
    metavar="GUARANTEE",
    help="Exit 1 unless this guarantee holds everywhere it applies: a property id, kind.id or a class. Repeatable.",
)
@click.option(
    "--require-proofs",
    type=click.Choice(["off", "warn", "refuse"]),
    default=None,
    help="What a table with no proof file means: nothing (off), a line (warn) or a failure (refuse). Default: the "
    "spec's engine.require_proofs, else off. A proof file that is changed or invalid always fails.",
)
@click.option(
    "--mas",
    "whole",
    is_flag=True,
    help="Also check the whole team (off by default): the budget handed between agents is conserved, messages whose "
    "order matters have one ordered sender, no ring of agents waits on each other. Each result is proven, bounded, "
    "unproven or violated; the last two exit 1.",
)
@click.option("--gaps", is_flag=True, help="Also list what is not checked.")
@click.option("-v", "--verbose", is_flag=True, help="List every guarantee, in words, and the composition by class.")
@click.option(
    "--trace",
    is_flag=True,
    help="Print the failing trace of each violation (for a spec: name the command that prints it).",
)
@click.option("--details", is_flag=True, help="Show the message of each violated invariant.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--certify", is_flag=True, help="With --plugin: keep the result as the plugin's certificate.")
@click.option("--spec", default=None, help="With --plugin: agent spec to run it under (JSON or a file).")
@click.option("--bad-params", default=None, help="With --plugin: JSON list of params the plugin must refuse.")
@click.option("--reply", default=None, help="With --plugin: what the simulated model answers when it is done.")
@click.option("--only", multiple=True, help="With --plugin: run only this invariant id (repeatable).")
@click.option("--params", default=None, help="With --plugin: JSON params the plugin is made with.")
@click.option(
    "--trace-dir",
    default=None,
    metavar="DIR",
    help="With --plugin design_pattern: also write each run there as JSON (implies --trace).",
)
def verify_cmd(
    target: str | None,
    kind: str | None,
    kinds: tuple[str, ...],
    overlays: tuple[Path, ...],
    run: bool,
    strict: bool,
    complete: bool,
    require: tuple[str, ...],
    require_proofs: str | None,
    whole: bool,
    gaps: bool,
    verbose: bool,
    trace: bool,
    details: bool,
    as_json: bool,
    certify: bool,
    spec: str | None,
    bad_params: str | None,
    reply: str | None,
    only: tuple[str, ...],
    params: str | None,
    trace_dir: str | None,
) -> None:
    """Say what the plugins of a spec guarantee, or check one plugin against its invariants."""
    import importlib.util

    if importlib.util.find_spec("mas.testkit") is None:
        raise click.ClickException("the checks live in mas-lab-testkit: pip install mas-lab-testkit")
    if kind is not None and target is None:
        _check_every_contract(
            kind, kinds, params=params, only=only, certify=certify, trace=trace, details=details, as_json=as_json
        )
    if kinds:
        raise click.UsageError("--kind goes with --plugin NAME, to narrow the contracts it is checked against")
    if kind is not None:
        _check_plugin(
            kind,
            target,
            spec=spec,
            bad_params=bad_params,
            reply=reply,
            only=only,
            params=params,
            certify=certify,
            trace=trace,
            trace_dir=trace_dir,
            details=details,
            as_json=as_json,
            spec_only=[
                flag
                for flag, given in (
                    ("--overlay", overlays),
                    ("--run", run),
                    ("--strict", strict),
                    ("--complete", complete),
                    ("--require", require),
                    ("--require-proofs", require_proofs),
                    ("--mas", whole),
                    ("--gaps", gaps),
                    ("--verbose", verbose),
                )
                if given
            ],
        )
    plugin_only = [
        flag
        for flag, given in (
            ("--certify", certify),
            ("--spec", spec),
            ("--bad-params", bad_params),
            ("--reply", reply),
            ("--only", only),
            ("--params", params),
            ("--trace-dir", trace_dir),
        )
        if given
    ]
    if plugin_only:
        raise click.UsageError(f"{', '.join(plugin_only)} go with --plugin KIND (a spec takes none of them)")
    if target is None:
        raise click.UsageError("give a SPEC to read, or --plugin NAME (or --plugin KIND TARGET) to check one plugin")
    manifest = Path(target)
    if not manifest.exists():
        raise click.BadParameter(
            f"{target} is not a file; to check one plugin, use: mas-ctl verify --plugin KIND {target}",
            param_hint="SPEC",
        )
    from mas.ctl.compile import CompileError, compile_manifest
    from mas.ctl.session.receive_api import receive_name, unmet_needs

    try:
        compiled = compile_manifest(manifest, list(overlays))
    except (CompileError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    docs = dict(compiled.agents) or (
        {str(compiled.agent.get("metadata", {}).get("name") or "agent"): compiled.agent} if compiled.agent else {}
    )
    if not docs:
        raise click.ClickException(f"{manifest} holds no agent: verify takes an Agent or a MAS manifest")
    agents = {}
    for agent_id, doc in docs.items():
        spec = doc.get("spec") or {}
        receive = receive_name(spec)
        findings = unmet_needs(spec, agent_id, receive, why="the spec names no receive API")
        agents[agent_id] = {"spec": spec, "findings": findings}
    cmd = [sys.executable, "-m", "mas.testkit.validate", "verify"] + (["--json"] if as_json else [])
    from mas.runtime.secrets import child_env

    payload = json.dumps(
        {
            "agents": agents,
            "run": run,
            "strict": strict,
            "complete": complete,
            "core_machines": bool(compiled.runtime_engine.get("require_core_machines")),
            "require": list(require),
            "require_proofs": require_proofs or str(compiled.runtime_engine.get("require_proofs") or "off"),
            "mas": whole,
            "gaps": gaps,
            "verbose": verbose,
            "trace": trace,
            "details": details,
        },
        default=str,
    )
    raise SystemExit(subprocess.run(cmd, input=payload, text=True, check=False, env=child_env({}, lab=True)).returncode)


def _check_every_contract(
    name: str,
    kinds: tuple[str, ...],
    *,
    params: str | None,
    only: tuple[str, ...],
    certify: bool,
    trace: bool,
    details: bool,
    as_json: bool,
) -> None:
    """One plugin against every contract it implements (the kit finds them from the registry); the checks run in the
    testkit, as a child process."""
    if certify:
        raise click.UsageError("--certify keeps one certificate per contract: name it, --plugin KIND TARGET")
    cmd = [sys.executable, "-m", "mas.testkit.validate", "plugin", name]
    for kind in kinds:
        cmd += ["--kind", kind]
    for inv_id in only:
        cmd += ["--only", inv_id]
    cmd += ["--params", params] if params else []
    cmd += ["--trace"] if trace else []
    cmd += ["--details"] if details else []
    cmd += ["--json"] if as_json else []
    from mas.runtime.secrets import child_env

    raise SystemExit(subprocess.run(cmd, check=False, env=child_env({}, lab=True)).returncode)


def _check_plugin(
    kind: str,
    target: str,
    *,
    spec: str | None,
    bad_params: str | None,
    reply: str | None,
    only: tuple[str, ...],
    params: str | None,
    certify: bool,
    trace: bool,
    trace_dir: str | None,
    details: bool,
    as_json: bool,
    spec_only: list[str],
) -> None:
    """One plugin against the invariants of its contract; the checks run in the testkit, as a child process."""
    if spec_only:
        raise click.UsageError(f"{', '.join(spec_only)} apply to a spec, not to --plugin")
    if trace_dir and (kind != "design_pattern" or certify):
        raise click.UsageError("--trace-dir writes the runs of a design pattern: use it with --plugin design_pattern")
    if certify:
        cmd = [sys.executable, "-m", "mas.testkit.validate", "certify", kind, target]
        cmd += ["--params", params] if params else []
    else:
        cmd = [sys.executable, "-m", "mas.testkit.validate", kind, target]
        for flag, value in (("--spec", spec), ("--bad-params", bad_params), ("--reply", reply)):
            cmd += [flag, value] if value else []
        if params and kind != "design_pattern":
            cmd += ["--params", params]
    for inv_id in () if certify else only:
        cmd += ["--only", inv_id]
    if trace_dir:
        cmd += ["--trace", trace_dir]
    elif trace:
        # a directory is for a design pattern's run files; the others take the flag alone
        cmd += ["--trace"]
    cmd += ["--details"] if details else []
    cmd += ["--json"] if as_json else []
    from mas.runtime.secrets import child_env

    raise SystemExit(subprocess.run(cmd, check=False, env=child_env({}, lab=True)).returncode)
