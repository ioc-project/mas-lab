#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Check a plugin against the invariants of its contract: ``mas-testkit validate design_pattern TARGET``.

TARGET is a registered pattern name (``react``), ``package.module:Class`` or ``path/to/file.py:Class``. The exit code is
0 when every invariant holds, 1 when one fails or cannot run, 2 for a bad command line.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import sys
from pathlib import Path

from mas.testkit import certify, verify
from mas.testkit import report as report_mod
from mas.testkit.contracts import base
from mas.testkit.contracts.design_pattern import (
    INVARIANTS,
    REGISTERED_FIRST_REPLY,
    _digest,
    export_traces,
    run_invariants,
)
from mas.testkit.contracts.design_pattern_world import Subject
from mas.testkit.contracts.dp_model import MODELS

DEFAULT_SPEC = {"communication": {"peers": ["b", "c"]}}
PLAIN_KINDS = tuple(k for k in certify.kinds() if k != "design_pattern")


def load_class(target: str) -> tuple[type, str]:
    """Resolve TARGET to ``(class, name the kernel is configured with)``."""
    return load_class_of(target, "design_pattern")


def load_class_of(target: str, category: str) -> tuple[type, str]:
    """Resolve a registered name, ``module:Class`` or ``file.py:Class`` of a plugin category."""
    if ":" not in target:
        from mas.runtime.registry import get_registry

        registry = get_registry()
        variant = registry.resolve_by_type(category, target) or registry.resolve(f"mas.{category}.{target}")
        if variant is None:
            raise SystemExit(f"error: no registered {category} {target!r}; give module:Class or file.py:Class")
        return variant.load_class(), target
    where, _, attr = target.partition(":")
    if where.endswith(".py"):
        path = Path(where).resolve()
        spec = importlib.util.spec_from_file_location(path.stem, path)
        if spec is None or spec.loader is None:
            raise SystemExit(f"error: cannot load {where}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[path.stem] = module
        spec.loader.exec_module(module)
    else:
        module = importlib.import_module(where)
    try:
        cls = getattr(module, attr)
    except AttributeError:
        raise SystemExit(f"error: {where} has no {attr}") from None
    # The kernel loads a registered pattern when it is configured, then the kit puts the class under test in its place.
    if category != "design_pattern":
        return cls, getattr(cls, "name", "") or cls.__name__
    from mas.runtime.registry import get_registry

    return cls, get_registry().default_for("design_pattern")


def _load_spec(raw: str | None) -> dict:
    if not raw:
        return dict(DEFAULT_SPEC)
    text = raw if raw.lstrip().startswith("{") else Path(raw).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"error: --spec is neither a JSON file nor JSON: {exc}") from None


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mas-testkit validate", description=__doc__)
    sub = parser.add_subparsers(dest="kind", required=True)
    dp = sub.add_parser("design_pattern", help="check a design pattern plugin")
    dp.add_argument("target")
    dp.add_argument(
        "--spec", help="the agent spec to run it under (JSON or a file); params go in design_pattern.params"
    )
    dp.add_argument("--bad-params", help="JSON list of params the pattern must refuse")
    dp.add_argument("--reply", help="what the simulated model answers when it is done (default: the word answer)")
    dp.add_argument(
        "--first-reply",
        help="what the simulated model says with its first tool call of a turn (a pattern that reads a plan from it)",
    )
    dp.add_argument("--only", action="append", help="run only this invariant id (repeatable)")
    dp.add_argument("--model", choices=MODELS, help="the reference schedule it follows (react, single_pass, cot)")
    dp.add_argument(
        "--trace",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="print the failing trace of each violation; with DIR also write every scenario's run there as JSON",
    )
    dp.add_argument("--details", action="store_true", help="show every invariant's message, skipped ones too")
    dp.add_argument("--json", action="store_true", dest="as_json")
    for plain in PLAIN_KINDS:
        sp = sub.add_parser(plain, help=f"check a {plain.replace('_', ' ')} plugin")
        sp.add_argument("target")
        sp.add_argument("--params", help="JSON settings the plugin is made with")
        sp.add_argument("--only", action="append", help="run only this invariant id (repeatable)")
        sp.add_argument("--trace", action="store_true", help="print the failing trace of each violation")
        sp.add_argument("--details", action="store_true", help="show every invariant's message, skipped ones too")
        sp.add_argument("--json", action="store_true", dest="as_json")
    every = sub.add_parser("plugin", help="check a plugin against every contract it implements")
    every.add_argument(
        "target", help="a registered name (every kind it is registered under), or module:Class with --kind"
    )
    every.add_argument("--kind", action="append", dest="only_kinds", help="only this kind (repeatable)")
    every.add_argument("--params", help="JSON settings the plugin is made with")
    every.add_argument("--only", action="append", help="run only this invariant id (repeatable)")
    every.add_argument("--trace", action="store_true", help="print the failing trace of each violation")
    every.add_argument("--details", action="store_true", help="show every invariant's message, skipped ones too")
    every.add_argument("--json", action="store_true", dest="as_json")
    cert = sub.add_parser("certify", help="check a plugin and keep the certificate")
    cert.add_argument("plugin_kind", choices=certify.kinds())
    cert.add_argument("target")
    cert.add_argument("--params", help="JSON params the plugin is configured with")
    cert.add_argument("--trace", action="store_true", help="print the failing trace of each violation")
    cert.add_argument("--details", action="store_true", help="show every invariant's message, skipped ones too")
    cert.add_argument("--json", action="store_true", dest="as_json")
    allp = sub.add_parser("certify-all", help="certify every registered plugin of every kind the kit covers")
    allp.add_argument("--out", help="write the certificates to this folder (a release ships them)")
    allp.add_argument(
        "--kind", action="append", dest="only_kinds", choices=certify.kinds(), help="only this kind (repeatable)"
    )
    allp.add_argument(
        "--changed",
        metavar="FILE",
        help="certify only the plugins these changed files can affect: FILE lists one path per line ('-' is stdin)",
    )
    allp.add_argument(
        "--jobs", type=_positive, default=1, metavar="N", help="certify N kinds at once, each in its own process"
    )
    allp.add_argument(
        "--allow-uncertifiable",
        action="store_true",
        help="do not fail on a plugin the kit cannot build (no optional libraries here; CI never passes it)",
    )
    allp.add_argument(
        "--no-vacuity",
        action="store_false",
        dest="vacuity",
        help="do not fail on an invariant that no registered plugin of its kind runs (skipped, or outside the "
        "contract, on every one: such a check could never turn a broken plugin red). CI never passes it",
    )
    allp.add_argument("--report", metavar="FILE", help="also write the report as JSON to FILE (for a CI job summary)")
    allp.add_argument("--json", action="store_true", dest="as_json")
    sub.add_parser("certificates", help="list the certificates kept, with their state").add_argument(
        "--json", action="store_true", dest="as_json"
    )
    ver = sub.add_parser(
        "verify",
        help="what is guaranteed about a spec; reads {agents, run, strict, complete, infra} as JSON on stdin",
    )
    ver.add_argument("--json", action="store_true", dest="as_json")
    ver.add_argument("--trace", action="store_true", help="name the command that shows each failing trace")
    ver.add_argument("--details", action="store_true", help="show each violated invariant's message")
    cm = sub.add_parser(
        "check-machine", help="check a machine.yaml (a plugin's own, or one of the kit) against the rules"
    )
    cm.add_argument("file", help="a machine/v1 file")
    exp = sub.add_parser("export-machine", help="write the table of a Mealy machine as JSON or a graph")
    exp.add_argument("name", help="a machine of the kit (activation, dp_scheduler, timer_inbox)")
    exp.add_argument("--format", choices=("json", "dot"), default="json")
    exp.add_argument("--depth", type=int, help="json and dot: only the states reached in this many inputs")
    chk = sub.add_parser(
        "check-graph", help="check a state graph dumped as JSON is exactly the machine's reachable graph"
    )
    chk.add_argument(
        "file", help="JSON: {machine, initial, states: [{var: value}], edges: [{from, to, input?, output?}]}"
    )
    chk.add_argument("--machine", help="the machine (default: the file's own `machine`)")
    chk.add_argument("--depth", type=int, help="compare the states reached in this many inputs (default: all)")
    chk.add_argument("--driven-only", action="store_true", help="leave out the inputs the kit cannot feed to the code")
    chk.add_argument("--ignore-loops", action="store_true", help="leave out the edges that end where they began")
    digest = sub.add_parser("digest")  # what the hash-seed check runs in a child process
    digest.add_argument("target")
    digest.add_argument("--spec")
    digest.add_argument("--reply")
    args = parser.parse_args(argv)
    if args.kind == "check-machine":
        return _check_machine(args)
    if args.kind == "export-machine":
        return _export_machine(args)
    if args.kind == "check-graph":
        return _check_graph(args)
    if args.kind == "digest":
        cls, name = load_class(args.target)
        print(json.dumps(_digest(Subject(cls, name, _load_spec(args.spec), reply=args.reply)), sort_keys=True))
        return 0

    if args.kind == "plugin":
        return _validate_every(args)
    if args.kind == "verify":
        payload = json.loads(sys.stdin.read() or "{}")
        report = verify.verify(
            payload.get("agents") or {},
            run=bool(payload.get("run")),
            strict=bool(payload.get("strict")),
            complete=bool(payload.get("complete")),
            require=payload.get("require") or None,
            infra=payload.get("infra"),
            core_machines=bool(payload.get("core_machines")),
            require_proofs=payload.get("require_proofs") or "off",
            mas=bool(payload.get("mas")),
        )
        print(
            json.dumps(report, indent=2)
            if args.as_json
            else verify.render(
                report,
                verbose=bool(payload.get("verbose")),
                gaps=bool(payload.get("gaps")),
                details=bool(payload.get("details")) or args.details,
                trace=bool(payload.get("trace")) or args.trace,
            )
        )
        return 0 if report["ok"] else 1
    if args.kind == "certify-all":
        changed = None
        if args.changed:
            text = sys.stdin.read() if args.changed == "-" else Path(args.changed).read_text(encoding="utf-8")
            changed = [Path(line.strip()) for line in text.splitlines() if line.strip()]
        report = certify.issue_all(
            args.only_kinds,
            out=Path(args.out) if args.out else None,
            changed=changed,
            jobs=args.jobs,
            vacuity=args.vacuity,
        )
        if args.report:
            Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2) if args.as_json else _print_all(report))
        # With --changed, certifying nothing is right (no changed file can affect a plugin); otherwise it is a miss.
        nothing = not report["certified"] and changed is None
        if nothing:
            print("error: no plugin was certified", file=sys.stderr)
        broken = report["failed"] or report["unchecked"] or report.get("vacuous")
        return 1 if nothing or broken or (report["uncertifiable"] and not args.allow_uncertifiable) else 0
    if args.kind == "certificates":
        rows = certify.listing()
        if args.as_json:
            print(json.dumps(rows, indent=2))
        for r in [] if args.as_json else rows:
            who = f"{r.get('kind', '?')} {r.get('name', '?')} {r.get('version') or '-'}"
            print(f"{r['state']:8} {who} {r.get('id', '')[:19]}")
        return 1 if any(r["state"] == "invalid" for r in rows) else 0
    if args.kind == "certify":
        cert = certify.issue(args.plugin_kind, args.target, json.loads(args.params or "{}"))
        rows = [(i["id"], i["statement"], i["verdict"], i["detail"]) for i in cert["invariants"]]
        data = report_mod.build(
            args.plugin_kind, cert["subject"]["name"], rows, traces=base.TRACES, with_traces=args.trace
        )
        data["certificate"] = cert["id"]
        if args.as_json:
            print(json.dumps({**cert, "report": data}, indent=2))
        else:
            print(report_mod.render(data, details=args.details, trace=args.trace))
            print(f"certificate {cert['id']}")
        return 0 if cert["holds"] else 1
    if args.kind in PLAIN_KINDS:
        return _validate_plain(args)
    if args.only and (unknown := set(args.only) - set(INVARIANTS)):
        parser.error(f"unknown invariant {sorted(unknown)}; known: {', '.join(INVARIANTS)}")
    cls, name = load_class(args.target)
    bad = json.loads(args.bad_params) if args.bad_params else None
    target = args.target if ":" in args.target else f"{cls.__module__}:{cls.__qualname__}"
    model = args.model or (args.target if args.target in MODELS else None)
    first = args.first_reply if args.first_reply is not None else REGISTERED_FIRST_REPLY.get(name)
    subject = Subject(
        cls, name, _load_spec(args.spec), bad, target=target, model=model, reply=args.reply, first_reply=first
    )
    report = run_invariants(subject, args.only)
    if args.trace:
        out = Path(args.trace)
        out.mkdir(parents=True, exist_ok=True)
        for run in export_traces(subject):
            (out / f"{run['pattern']}.{run['name']}.json").write_text(json.dumps(run, indent=1), encoding="utf-8")
    return _print_report("design_pattern", report, args.target, args.as_json, args.details, args.trace is not None)


def _machine(name: str):
    from mas.testkit import machines

    try:
        return machines.get(name)
    except KeyError as exc:
        raise SystemExit(f"error: {exc.args[0]}") from None


def _check_machine(args: argparse.Namespace) -> int:
    """A machine spec read, checked for well-formedness, totality and determinism, and held to its own properties."""
    from mas.runtime.machines.spec import check_properties, load_file

    try:
        machine = load_file(args.file)
        bad = check_properties(machine)
    except (OSError, ValueError) as exc:
        print(f"{args.file}: refused: {exc}")
        return 1
    for line in bad:
        print(f"  {line}")
    verdict = f"breaks {len(bad)} properties" if bad else "a well formed, total machine that keeps its properties"
    print(f"{machine.name}: {verdict}")
    return 1 if bad else 0


def _export_machine(args: argparse.Namespace) -> int:
    from mas.testkit.machines import export

    machine = _machine(args.name)
    if args.format == "dot":
        print(export.to_dot(machine, args.depth), end="")
    else:
        print(json.dumps(export.to_json(machine, args.depth), indent=1))
    return 0


def _check_graph(args: argparse.Namespace) -> int:
    from mas.testkit.machines import export

    try:
        graph = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: cannot read {args.file}: {exc}") from None
    name = args.machine or (graph.get("machine") if isinstance(graph, dict) else None)
    if not name:
        raise SystemExit("error: the graph names no machine; give --machine")
    machine = _machine(name)
    diffs = export.compare(machine, graph, args.depth, driven_only=args.driven_only, ignore_loops=args.ignore_loops)
    depth = "all" if args.depth is None else args.depth
    if diffs:
        print(f"{machine.name}: the graph is not the table's (depth {depth}), {len(diffs)} differences")
        for line in diffs[:50]:
            print(f"  {line}")
        return 1
    print(f"{machine.name}: the graph is exactly the table's (depth {depth})")
    return 0


def _print_all(report: dict) -> str:
    lines = [f"{len(report['certified'])} plugins certified"]
    if report.get("skipped"):
        lines.append(f"{len(report['skipped'])} plugins skipped: no changed file can affect them")
    for key, label in (
        ("failed", "FAILED"),
        ("unchecked", "NOT CHECKED"),
        ("vacuous", "VACUOUS"),
        ("uncertifiable", "not certifiable"),
    ):
        for r in report.get(key, []):
            what = r.get("invariant") or r.get("why") or ""
            lines.append(f"  {label} {r['kind']} {r['plugin']} {what} {r.get('detail', '')[:100]}".rstrip())
    for r in report.get("notes", []):
        lines.append(f"  NOTE {r['kind']} {r['plugin']}: {r['note']}")
    return "\n".join(lines)


def _print_report(
    kind: str,
    report: list[tuple[str, str, str, str]],
    target: str,
    as_json: bool,
    details: bool = False,
    trace: bool = False,
) -> int:
    """The report of one check: grouped by severity, class and tier with the rating, the violated properties, and,
    on request, every message (``details``) and the failing trace of each violation (``trace``)."""
    data = report_mod.build(kind, target, report, traces=base.TRACES, with_traces=trace)
    if as_json:
        print(json.dumps({"target": target, "ok": data["ok"], **data}, indent=2))
    else:
        print(report_mod.render(data, details=details, trace=trace))
    return 0 if data["ok"] else 1


def kinds_of(target: str, only: list[str] | None = None) -> list[str]:
    """The kinds a plugin is checked against: every kind the kit covers that the registry has a plugin of this name
    under, narrowed by ``only``. A ``module:Class`` or ``file.py:Class`` carries no registration, so it needs
    ``only``."""
    known = certify.kinds()
    if unknown := sorted(set(only or ()) - set(known)):
        raise SystemExit(f"error: no contract of kind {unknown}; known: {', '.join(known)}")
    if ":" in target:
        if not only:
            raise SystemExit(f"error: {target} is not registered: say which contracts to check it against with --kind")
        return list(only)
    from mas.runtime.registry import get_registry

    registry = get_registry()
    held = [k for k in known if registry.entries_named(target, certify._category(k))]
    if not held:
        raise SystemExit(
            f"error: no registered plugin {target!r} of a kind the kit covers; give module:Class with --kind"
        )
    chosen = [k for k in held if not only or k in only]
    if not chosen:
        raise SystemExit(f"error: {target!r} is registered as {', '.join(held)}, not as {', '.join(only or [])}")
    return chosen


def _validate_every(args: argparse.Namespace) -> int:
    """Every contract the plugin implements, one report each; exit 1 when one of them fails."""
    params = json.loads(args.params or "{}")
    results, worst = [], 0
    for name in kinds_of(args.target, args.only_kinds):
        k = certify.kind(name)
        cls, plugin = k.load(args.target)
        report = k.run(cls, plugin, params, args.only)
        if args.only and not report:
            continue  # the invariant belongs to another kind
        data = report_mod.build(name, args.target, report, traces=base.TRACES, with_traces=args.trace)
        results.append({"kind": name, **data})
        if not args.as_json:
            print(report_mod.render(data, details=args.details, trace=args.trace))
        worst = max(worst, 0 if data["ok"] else 1)
    if args.as_json:
        print(json.dumps({"target": args.target, "ok": worst == 0, "kinds": results}, indent=2))
    return worst


def _validate_plain(args: argparse.Namespace) -> int:
    k = certify.kind(args.kind)
    cls, name = k.load(args.target)
    report = k.run(cls, name, json.loads(args.params or "{}"), args.only)
    return _print_report(args.kind, report, args.target, args.as_json, args.details, args.trace)


if __name__ == "__main__":
    sys.exit(main())
