#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/ci_testkit_tests.py"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_testkit_tests.py"
T = "testkit/tests/"
FILES = {
    f"{T}test_retrier_kit_catches.py": "from mas.testkit.contracts import retrier",
    f"{T}test_codec_kit_catches.py": "codec",
    f"{T}test_catalog.py": "retrier is mentioned",
    f"{T}identity_kit_bases.py": "",
}
SRC = "testkit/src/mas/testkit/"


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("ci_testkit_tests", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


def pick(mod, paths, event="pull_request", ref="refs/pull/1/merge"):
    return mod.select(paths, event=event, ref=ref, test_files=FILES)


def test_everything_runs_on_main_tags_and_manual_runs(mod):
    assert pick(mod, [], event="push", ref="refs/heads/main") == [mod.ALL]
    assert pick(mod, [], event="push", ref="refs/tags/v1") == [mod.ALL]
    assert pick(mod, [], event="workflow_dispatch") == [mod.ALL]


@pytest.mark.parametrize(
    "path",
    [
        f"{SRC}certify.py",
        f"{SRC}mocks/layer.py",
        f"{SRC}contracts/unnamed_kit.py",
        "testkit/pyproject.toml",
        f"{T}identity_kit_bases.py",
        "runtime/src/mas/runtime/kernel/x.py",
        "library-standard/src/mas/library/standard/x.py",
        "lab/components/core/src/mas/lab/x.py",
        ".github/workflows/plugin-certificates.yml",
        "Taskfile.yml",
    ],
)
def test_core_changes_run_everything(mod, path):
    assert pick(mod, [path]) == [mod.ALL]


def test_a_kit_change_runs_the_tests_that_name_it(mod):
    assert pick(mod, [f"{SRC}contracts/retrier.py"]) == [f"{T}test_catalog.py", f"{T}test_retrier_kit_catches.py"]
    assert pick(mod, [f"{SRC}catalog/contracts.d/codec.yaml"]) == [f"{T}test_codec_kit_catches.py"]


def test_a_changed_test_runs_itself(mod):
    assert pick(mod, [f"{T}test_codec_kit_catches.py"]) == [f"{T}test_codec_kit_catches.py"]


def test_unrelated_files_run_nothing(mod):
    assert pick(mod, ["docs/x.md", "library-standard/tests/test_x.py"]) == []
    assert mod.format_outputs([]) == "run=false\ntests=\n"
    assert mod.format_outputs(["a", "b"]) == "run=true\ntests=a b\n"


def test_a_core_change_wins_over_a_kit_change(mod):
    assert pick(mod, [f"{SRC}contracts/retrier.py", f"{SRC}rating.py"]) == [mod.ALL]


def test_every_real_kit_test_is_found_by_its_contract(mod):
    tests = mod.load_tests()
    graph = mod.import_graph()
    contracts = sorted(c.stem for c in (mod.REPO_ROOT / SRC / "contracts").glob("*.py") if c.stem != "__init__")
    assert tests and contracts
    # a contract no test names is allowed only as a helper that other contracts import: their tests cover it
    unmatched = [c for c in contracts if not mod.tests_for_kit(c, tests)]
    helpers = [c for c in unmatched if mod.dependants(f"{SRC}contracts/{c}.py", graph)]
    assert unmatched == helpers, f"contracts with neither a test nor a dependant: {set(unmatched) - set(helpers)}"


def real(mod, path):
    """What a pull request that changes only ``path`` runs, against the real tests and the real import graph."""
    return mod.select(
        [path], event="pull_request", ref="refs/pull/1/merge", test_files=mod.load_tests(), graph=mod.import_graph()
    )


def names(selected):
    return {Path(p).name for p in selected}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (f"{SRC}contracts/retrier.py", "test_retrier_kit_catches.py"),
        (f"{SRC}contracts/turn_end.py", "test_turn_end_kit_catches.py"),
        (f"{SRC}catalog/contracts.d/secret_store.yaml", "test_secret_store_kit_catches.py"),
        (f"{SRC}contracts/identity_invariants.py", "test_identity_kit_catches.py"),  # imported by identity.py
        (f"{SRC}mocks/identity.py", "test_identity_kit_catches.py"),
        (f"{SRC}contracts/skill_world.py", "test_skill_tools_kit_catches.py"),  # imported by four skill kits
        (f"{SRC}contracts/skill_world.py", "test_skill_catalog_kit_catches.py"),
        (f"{SRC}contracts/design_pattern_world.py", "test_checkpoint_store_kit_catches.py"),
        (f"{SRC}machines/dp_scheduler.py", "test_design_pattern_kit_catches.py"),
    ],
)
def test_a_real_contract_selects_the_tests_of_every_kit_that_reaches_it(mod, path, expected):
    selected = real(mod, path)
    assert selected != [mod.ALL]
    assert expected in names(selected)


def test_a_real_leaf_contract_selects_only_its_own_tests(mod):
    selected = real(mod, f"{SRC}contracts/retrier.py")
    assert selected != [mod.ALL] and "test_retrier_kit_catches.py" in names(selected)
    assert "test_turn_end_kit_catches.py" not in names(selected)


def test_a_shared_helper_selects_its_dependants(mod):
    graph = {
        f"{SRC}contracts/alpha.py": {f"{SRC}contracts/base.py"},
        f"{SRC}contracts/beta.py": {f"{SRC}contracts/helper.py"},
        f"{SRC}contracts/helper.py": {f"{SRC}contracts/base.py"},
        f"{SRC}contracts/gamma.py": set(),
    }
    files = {
        f"{T}test_alpha_kit_catches.py": "alpha",
        f"{T}test_beta_kit_catches.py": "beta",
        f"{T}test_gamma_kit_catches.py": "gamma",
    }
    base = mod.select(
        [f"{SRC}contracts/base.py"], event="pull_request", ref="r", test_files=files, graph=graph
    )  # base itself has no test: it reaches a and b through helper
    assert base == [f"{T}test_alpha_kit_catches.py", f"{T}test_beta_kit_catches.py"]
    helper = mod.select([f"{SRC}contracts/helper.py"], event="pull_request", ref="r", test_files=files, graph=graph)
    assert helper == [f"{T}test_beta_kit_catches.py"]
    assert mod.dependants(f"{SRC}contracts/base.py", graph) == {
        f"{SRC}contracts/alpha.py",
        f"{SRC}contracts/beta.py",
        f"{SRC}contracts/helper.py",
    }


def test_a_helper_no_contract_imports_runs_everything(mod):
    graph = {f"{SRC}contracts/a.py": set()}
    files = {f"{T}test_a_kit_catches.py": "a"}
    one = mod.select([f"{SRC}mocks/orphan.py"], event="pull_request", ref="r", test_files=files, graph=graph)
    assert one == [mod.ALL]
    init = mod.select([f"{SRC}contracts/__init__.py"], event="pull_request", ref="r", test_files=files, graph=graph)
    assert init == [mod.ALL]


def test_a_helper_with_a_dependant_no_test_names_runs_everything(mod):
    graph = {f"{SRC}contracts/a.py": {f"{SRC}contracts/base.py"}, f"{SRC}contracts/z.py": {f"{SRC}contracts/base.py"}}
    files = {f"{T}test_a_kit_catches.py": "a"}
    got = mod.select([f"{SRC}contracts/base.py"], event="pull_request", ref="r", test_files=files, graph=graph)
    assert got == [mod.ALL]


def test_the_real_import_graph_sees_lazy_and_transitive_imports(mod):
    graph = mod.import_graph()
    base = f"{SRC}contracts/base.py"
    users = {Path(m).stem for m in mod.dependants(base, graph)}
    assert {"design_pattern", "retrier", "turn_end", "identity_scheme"} <= users
    skill = {Path(m).stem for m in mod.dependants(f"{SRC}contracts/skill_world.py", graph)}
    assert {"skill_tools", "skill_catalog", "skill_impl", "skill_shell"} <= skill
    ident = {Path(m).stem for m in mod.dependants(f"{SRC}contracts/identity_invariants.py", graph)}
    assert {"identity", "identity_scheme"} <= ident  # identity_scheme reaches it through identity


def test_a_deleted_file_is_a_changed_file(mod, tmp_path, monkeypatch):
    import subprocess

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "gone.py").write_text("x = 1\n")
    (tmp_path / "old.py").write_text("y = 2\n" * 20)
    (tmp_path / "keep.py").write_text("z = 3\n")
    git("add", ".")
    git("commit", "-qm", "one")
    (tmp_path / "gone.py").unlink()
    (tmp_path / "old.py").rename(tmp_path / "new.py")
    (tmp_path / "keep.py").write_text("z = 4\n")
    git("add", "-A")
    git("commit", "-qm", "two")
    monkeypatch.setattr(mod.ci_paths, "REPO_ROOT", tmp_path)
    assert mod.ci_paths.changed_files("HEAD~1", "HEAD") == ["gone.py", "keep.py", "new.py", "old.py"]


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "plugin-certificates.yml"


def _glob(pattern: str) -> "re.Pattern[str]":
    """A GitHub Actions path filter as a regular expression: ``**`` crosses folders, ``*`` does not."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def _workflow_paths() -> list[str]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return doc.get("on", doc.get(True))["pull_request"]["paths"]


PROBES = [
    "runtime/src/mas/runtime/kernel/x.py",
    "runtime/pyproject.toml",
    "runtime/tests/test_x.py",
    "ctl/src/mas/ctl/x.py",
    "library-standard/src/mas/library/standard/x.py",
    "library-standard/pyproject.toml",
    "library-standard/tests/test_x.py",
    "library-standard/README.md",
    "lab/components/core/src/mas/lab/x.py",
    "lab/components/core/pyproject.toml",
    "lab/components/core/tests/test_x.py",
    "testkit/src/mas/testkit/certify.py",
    "testkit/tests/test_certify_changed.py",
    "testkit/pyproject.toml",
    ".github/workflows/plugin-certificates.yml",
    ".github/workflows/ci.yml",
    ".github/actions/setup-mas/action.yml",
    "pyproject.toml",
    "uv.lock",
    "Taskfile.yml",
    "scripts/ci_testkit_tests.py",
    "scripts/ci_paths.py",
    "scripts/gen_docs.py",
    "docs/references/verify.md",
    "README.md",
    "CHANGELOG.md",
]


@pytest.mark.parametrize("path", PROBES)
def test_the_workflow_starts_exactly_when_the_selector_would_run_something(mod, path):
    # kills: a path the selector reacts to that never starts the workflow, or the reverse
    starts = any(_glob(p).match(path) for p in _workflow_paths())
    runs = bool(real(mod, path))
    assert starts == runs, f"{path}: workflow starts={starts}, selector runs tests={runs}"


def test_the_workflow_paths_name_every_core_trigger(mod):
    patterns = _workflow_paths()
    for prefix in mod.CORE_PREFIXES:
        assert any(p.startswith(prefix) for p in patterns), prefix
    for exact in mod.CORE_EXACT:
        assert exact in patterns, exact
    assert "testkit/**" in patterns


def test_docs_alone_never_start_the_workflow():
    for path in ("docs/references/verify.md", "README.md", "docs/index.md", "CHANGELOG.md"):
        assert not any(_glob(p).match(path) for p in _workflow_paths()), path
