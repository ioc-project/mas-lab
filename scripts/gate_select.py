#!/usr/bin/env python3
#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which checks a diff needs, for ``scripts/gate.sh``.

Reuses the CI selectors: ``ci_paths`` (which jobs the changed paths start), ``ci_testkit_tests`` (which of the
testkit's own tests) and ``ci_certify_scope`` (which plugins to certify). The plan is the work CI would do for the
same diff, run in one place with no coverage; ``--full`` plans every job. It prints what it skips, so a narrow plan is
never silent. Run the full plan once before handing a unit over.

``--plan`` prints the steps; ``--run`` runs them in order and stops at the first red (``--keep-going`` runs all).
Developer tooling: it reads no setting from the environment.
"""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_certify_scope  # noqa: E402
import ci_paths  # noqa: E402
import ci_testkit_tests as selector  # noqa: E402

REPO_ROOT = ci_paths.REPO_ROOT

# The trees a flag runs, as the Taskfile's verify-* tasks name them.
REPO_TESTS = (
    "tests/test_tutorial_manifests_strict.py",
    "tests/test_tutorial_manifests_resolve_refs.py",
    "tests/test_oss_agent_manifests_strict.py",
    "tests/test_lab_manifests_strict.py",
    "tests/test_shipped_manifest_separation.py",
    "tests/test_workspace_imports.py",
    "tests/test_mkdocs_github_stats.py",
    "tests/test_diff_cover_changed.py",
    "tests/test_ruff_changed.py",
    "tests/test_ci_paths.py",
    "tests/test_ci_python.py",
    "tests/test_ci_gate.py",
    "tests/test_ci_certify_summary.py",
    "tests/test_ci_testkit_tests.py",
    "tests/test_ci_gate_parity.py",
    "tests/test_no_raw_threads.py",
    "tests/test_docker_smoke.py",
)
UNIT_TREES = {
    "repo": REPO_TESTS,
    "runtime": ("runtime/tests/",),
    "ctl": ("ctl/tests/",),
    "lab_unit": (
        "lab/components/core/tests/",
        "lab/components/bench/tests/",
        "lab/tests/benchmark/test_experiment_schema.py",
    ),
    "controller": ("lab/components/controller/tests/",),
    "smoke": (
        "tests/test_lab_smoke_benchmark.py",
        "tests/test_envelope_prompt_parity.py",
        "tests/test_lab_cache_invalidation.py",
    ),
    "golden": (
        "tests/test_golden_run_events.py",
        "tests/test_golden_labs_run.py",
        "tests/test_lab_golden_manifest.py",
        "lab/components/bench/tests/test_golden_labs.py",
    ),
    "tutorials": ("tests/tutorials/",),
}
# Run by their own task, not by the gate (they need a live server, node, or the chat smoke).
NOT_IN_GATE = {
    "validate": "task validate",
    "hitl": "task verify-hitl",
    "demo_ui": "task verify-demo-ui",
    "mcp": "the compliance workflow",
    "a2a": "the compliance workflow",
}
GATE_ARGS = ("-q", "--tb=line", "--dist", "worksteal", "--durations=25", "--durations-min=1.0")


def step(name: str, argv: list[str], *, why: str = "") -> dict:
    return {"name": name, "argv": argv, "why": why}


def plan(
    paths: list[str], *, full: bool, python: str, workers: int, basetemp: str | None, workdir: Path
) -> tuple[list[dict], list[str]]:
    """``(steps, skipped)``: the commands to run, and one line for everything left out and why."""
    flags = ci_paths.classify([] if full else paths, force_all=full)
    steps: list[dict] = []
    skipped: list[str] = []
    steps.append(step("literals", ["python3", "scripts/check_literals.py"]))
    if full or {"pyproject.toml", "uv.lock"} & set(paths) or any(p.endswith("/pyproject.toml") for p in paths):
        steps.append(step("lock", ["uv", "lock", "--check"], why="a pyproject.toml or uv.lock changed"))
    else:
        skipped.append("lock: no pyproject.toml or uv.lock in the diff")
    steps.append(step("ruff check", ["python3", "scripts/ruff_changed.py", "check"]))
    steps.append(step("ruff format", ["python3", "scripts/ruff_changed.py", "format-check"]))
    if flags["docs"]:
        steps.append(step("generated docs", [python, "scripts/gen_docs.py", "--check"]))
    else:
        skipped.append("generated docs: no docs, schema or generator path in the diff")

    pytest = [python, "-m", "pytest", *GATE_ARGS, "-n", str(workers)]
    if basetemp:
        pytest += ["--basetemp", basetemp]
    unit = [p for flag, trees in UNIT_TREES.items() if flags[flag] for p in trees]
    if unit:
        why = "flags " + ", ".join(f for f in UNIT_TREES if flags[f])
        steps.append(step("unit tests", [*pytest, *dict.fromkeys(unit)], why=why))
    for flag in sorted(UNIT_TREES):
        if not flags[flag]:
            skipped.append(f"{flag}: no path in the diff starts this job")
    for flag, library in ((f, p.rstrip("/")) for f, p in ci_paths.LIBRARIES.items()):
        if flags[flag]:
            steps.append(step(library, [*pytest, f"{library}/tests"], why="its own session (some have a conftest)"))
        else:
            skipped.append(f"{library}: not touched")

    tk = selector.select(paths, event="push" if full else "pull_request", ref="", test_files=selector.load_tests())
    if tk == [selector.ALL]:
        steps.append(step("testkit tests", [*pytest, selector.ALL], why="the diff reaches the testkit's core"))
    elif tk:
        steps.append(step("testkit tests", [*pytest, *tk], why=f"{len(tk)} test files reach the diff"))
    else:
        skipped.append("testkit tests: no testkit test reaches the diff")

    scope = None if full else ci_certify_scope.scope(paths)
    certify = [python, "scripts/certify_all.py", "--jobs", str(workers)]
    if full:
        steps.append(step("certify-all", certify, why="every plugin"))
    elif scope is None:
        skipped.append("certify-all: the diff reaches every plugin (packaging); run with --full")
    elif any(p not in paths for p in scope):
        listing = workdir / "changed-files.txt"
        listing.write_text("".join(f"{p}\n" for p in scope), encoding="utf-8")
        steps.append(step("certify-all", [*certify, "--changed", str(listing)], why="plugins the diff reaches"))
    else:
        skipped.append("certify-all: no plugin is reached by the diff")
    for flag, task in NOT_IN_GATE.items():
        if flags[flag]:
            skipped.append(f"{flag}: the diff starts it; run {task}")
    return steps, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=None, help="git base of the diff (default: origin/main)")
    parser.add_argument("--full", action="store_true", help="every job and every test, as CI runs on main")
    parser.add_argument("--run", action="store_true", help="run the steps (default: print them)")
    parser.add_argument("--keep-going", action="store_true", help="with --run: do not stop at the first red")
    parser.add_argument("--python", default=sys.executable, help="python of the venv that has the packages")
    parser.add_argument("--workers", type=int, default=2, help="xdist workers (at most 2)")
    parser.add_argument("--basetemp", default=None)
    parser.add_argument("--only", action="append", help="run only the step with this name (repeatable)")
    args = parser.parse_args(argv)
    workers = max(1, min(2, args.workers))
    paths = ci_paths.changed_files(args.base or ci_paths.default_base(), "HEAD")
    with tempfile.TemporaryDirectory(prefix="gate-") as tmp:
        steps, skipped = plan(
            paths, full=args.full, python=args.python, workers=workers, basetemp=args.basetemp, workdir=Path(tmp)
        )
        if args.only:
            steps = [s for s in steps if s["name"] in args.only]
        print(f"gate: {len(paths)} changed paths, {'full' if args.full else 'selected'} plan, {workers} workers")
        for s in steps:
            print(f"  run   {s['name']}: {s['why'] or 'always'}")
        for line in skipped:
            print(f"  skip  {line}")
        if not args.run:
            for s in steps:
                print("  $ " + " ".join(shlex.quote(a) for a in s["argv"]))
            return 0
        failed: list[str] = []
        timings: list[tuple[str, float]] = []
        for s in steps:
            print(f"\n== {s['name']}", flush=True)
            started = time.monotonic()
            code = subprocess.run(s["argv"], cwd=REPO_ROOT, check=False).returncode
            timings.append((s["name"], time.monotonic() - started))
            if code:
                failed.append(s["name"])
                if not args.keep_going:
                    break
        print("\ngate timings (seconds):")
        for name, took in timings:
            print(f"  {took:8.1f}  {name}")
        print(f"gate: {'RED: ' + ', '.join(failed) if failed else 'green'}")
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
