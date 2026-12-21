#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``certify-all --changed``: a pull request certifies only the plugins its changed files can affect."""

from __future__ import annotations

import json
from pathlib import Path

import mas.testkit
import pytest
from mas.testkit import certify, validate
from mas.testkit.certify import affected, inputs, kind, registered

KIND = "admission"


def _plugin(name: str):
    k = kind(KIND)
    assert k is not None
    cls, _ = k.load(name)
    return k, cls


def _a_file_of(name: str) -> Path:
    k, cls = _plugin(name)
    return next(p for p in sorted(inputs(k, cls)) if "admission" in p.parts and p.suffix == ".py")


def test_a_change_to_a_file_a_plugin_depends_on_affects_it() -> None:
    # kills: a plugin skipped although its own source changed
    k, cls = _plugin("fixed")
    assert affected({_a_file_of("fixed")}, KIND, k, cls)


def test_a_change_elsewhere_does_not_affect_it(tmp_path: Path) -> None:
    # kills: every plugin recertified for a change that cannot move its verdict
    k, cls = _plugin("fixed")
    assert not affected({(tmp_path / "README.md").resolve(), Path("docs/guide.md").resolve()}, KIND, k, cls)


def test_a_change_to_the_kinds_catalogue_affects_it() -> None:
    # kills: a contract edited without its plugins being checked again
    k, cls = _plugin("fixed")
    catalog = Path(mas.testkit.__file__).parent / "catalog"
    assert affected({(catalog / "contracts.d" / f"{KIND}.yaml").resolve()}, KIND, k, cls)
    assert not affected({(catalog / "contracts.d" / "retrier.yaml").resolve()}, KIND, k, cls)


def test_a_change_to_the_testkit_machinery_affects_every_plugin() -> None:
    # kills: a certificate built by changed code and not rebuilt
    k, cls = _plugin("fixed")
    assert affected({(Path(mas.testkit.__file__).parent / "rating.py").resolve()}, KIND, k, cls)


def test_certify_all_with_nothing_changed_certifies_nothing(tmp_path: Path) -> None:
    # kills: a pull request that changes no plugin still running them all
    report = certify.issue_all([KIND], out=tmp_path, changed=[Path("docs/guide.md")])
    assert report["certified"] == [] and report["failed"] == []
    assert {r["plugin"] for r in report["skipped"]} == set(registered(KIND))
    assert not list(tmp_path.rglob("*.json"))


def test_certify_all_certifies_the_plugins_a_change_affects(tmp_path: Path) -> None:
    # kills: an affected plugin left without its certificate
    report = certify.issue_all([KIND], out=tmp_path, changed=[_a_file_of("fixed")])
    assert "fixed" in {r["plugin"] for r in report["certified"]}
    assert report["failed"] == [] and report["skipped"] == []
    assert list(tmp_path.rglob("fixed-*.json"))


def test_the_command_reads_the_changed_files_from_a_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # kills: --changed ignored, or its file read as one path
    listing = tmp_path / "changed.txt"
    listing.write_text("docs/guide.md\n\n", encoding="utf-8")
    code = validate.main(
        ["certify-all", "--kind", KIND, "--changed", str(listing), "--out", str(tmp_path / "c"), "--json"]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["certified"] == [] and len(report["skipped"]) == len(registered(KIND))


# ---- what a change to the kit's own files can affect ---------------------------------------------------------------


def _kit(*parts: str) -> Path:
    return Path(mas.testkit.__file__).parent.resolve().joinpath(*parts)


def _hits(kind_name: str, name: str, *parts: str) -> bool:
    k = kind(kind_name)
    assert k is not None
    cls, _ = k.load(name)
    return affected({_kit(*parts)}, kind_name, k, cls)


@pytest.mark.parametrize(
    "parts",
    [
        ("catalog", "contracts.yaml"),
        ("mocks", "library.yaml"),
        ("contracts", "base.py"),
        ("contracts", "__init__.py"),
        ("catalog.py",),
        ("rating.py",),
        ("hostenv.py",),
        ("ctl", "cli_helpers.py"),
        ("a_module_added_or_deleted.py",),  # a path that is not on disk (deleted): still the kit's machinery
    ],
)
def test_a_shared_file_of_the_kit_affects_every_plugin(parts: tuple[str, ...]) -> None:
    # kills: a change to the shared catalogue, the mocks' data or a base module skipping certification
    assert _hits("admission", "fixed", *parts)
    assert _hits("identity_scheme", "none", *parts)
    assert _hits("retrier", "native", *parts)


def test_a_helper_a_contract_imports_affects_the_kinds_that_use_it() -> None:
    # kills: identity_invariants.py (imported by the identity contract, not named in its checks) changing unseen
    assert _hits("identity_scheme", "none", "contracts", "identity_invariants.py")
    assert _hits("identity_scheme", "signed_badge", "mocks", "identity.py")
    assert _hits("skill_tools", "tools", "contracts", "skill_world.py")
    assert _hits("design_pattern", "cot", "machines", "dp_scheduler.py")
    assert _hits("design_pattern", "cot", "contracts", "design_pattern_world.py")


def test_a_file_of_an_unrelated_kind_affects_no_other() -> None:
    # kills: every change to the kit certifying everything
    assert not _hits("admission", "fixed", "contracts", "identity_invariants.py")
    assert not _hits("admission", "fixed", "contracts", "skill_world.py")
    assert not _hits("admission", "fixed", "contracts", "retrier.py")
    assert not _hits("retrier", "native", "catalog", "contracts.d", "admission.yaml")
    assert not _hits("identity_scheme", "none", "contracts", "design_pattern_world.py")
    assert not _hits("admission", "fixed", "machines", "dp_scheduler.py")
    assert not _hits("admission", "fixed", "mocks", "layer.py")


def test_the_fingerprint_hashes_what_a_change_can_affect() -> None:
    # kills: a certificate that stays valid after a shared file changed (the fingerprint and `affected` disagree)
    root = _kit()
    k = kind("identity_scheme")
    assert k is not None
    hashed = set(certify._kit_inputs(k))
    for parts in [
        ("catalog", "contracts.yaml"),
        ("contracts", "base.py"),
        ("contracts", "identity_invariants.py"),
        ("mocks", "identity.py"),
        ("mocks", "library.yaml"),
        ("certify.py",),
        ("catalog", "contracts.d", "identity_scheme.yaml"),
    ]:
        assert root.joinpath(*parts) in hashed, parts
    assert root / "contracts" / "retrier.py" not in hashed
    assert root / "catalog" / "contracts.d" / "retrier.yaml" not in hashed


def test_the_fingerprint_moves_when_a_helper_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # kills: a fingerprint blind to a contract's helper module
    k = kind("identity_scheme")
    assert k is not None
    cls, _ = k.load("none")
    before = certify.fingerprint(k, cls, {})["checks"]
    helper = _kit("contracts", "identity_invariants.py")
    real = Path.read_bytes

    def patched(self: Path) -> bytes:
        return real(self) + b"#" if self == helper else real(self)

    monkeypatch.setattr(Path, "read_bytes", patched)
    assert certify.fingerprint(k, cls, {})["checks"] != before


def test_every_kind_has_inputs_and_a_fingerprint() -> None:
    # kills: an import form the closure cannot follow (``from mas.testkit import machines``) breaking a whole kind
    for name in certify.kinds():
        k = kind(name)
        assert k is not None
        assert certify._kit_inputs(k), name
        assert _kit("certify.py") in certify._kit_inputs(k), name


@pytest.mark.parametrize("name", certify.kinds())
def test_every_source_a_kind_names_exists_and_holds_files(name: str) -> None:
    # kills: a renamed or moved file left in a kind's ``kernel`` or ``checks``, whose verdict then ignores it
    import mas.runtime

    k = kind(name)
    assert k is not None
    runtime = Path(mas.runtime.__file__).parent
    for part in k.kernel:
        files = certify.tree_of(part, runtime)
        assert files, f"{name}: kernel entry {part!r} names no source file"
        assert all(p.is_file() and p.read_bytes() for p in files), (
            f"{name}: kernel entry {part!r} hashes a file that is not a real one"
        )
        assert certify._digest(files, runtime.parents[3]) != certify._digest([], None), (
            f"{name}: {part!r} hashes to nothing"
        )
    for part in k.checks:
        assert (Path(mas.testkit.__file__).parent / part).exists(), f"{name}: check {part!r} does not exist"
