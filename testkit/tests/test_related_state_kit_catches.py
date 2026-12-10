#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The related state kit is mutation-tested: each broken plugin turns its named invariant red; registered ones pass."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from mas.library.standard.plugins.related_state.copy_dir import CopyDirRelatedState
from mas.library.standard.plugins.related_state.git_worktree import GitWorktreeRelatedState
from mas.runtime import hostenv
from mas.runtime.boundary.related_state import RelatedStateRef
from mas.testkit.certify import known_findings
from mas.testkit.contracts.related_state import (
    INVARIANTS,
    RelatedStateConformance,
    RelatedStateSubject,
    run_invariants,
    subject_for,
)


@pytest.fixture(autouse=True, scope="module")
def _host_environment():
    """git is run with the host's environment, which a test process has not installed."""
    if not hostenv.installed():
        hostenv.install(os.environ)


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(root.rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def _replace(src: Path, dst: Path) -> None:
    """Swap *dst* for a copy of *src*; a failure puts *dst* back as it was."""
    staged, old = dst.with_name(dst.name + ".new"), dst.with_name(dst.name + ".old")
    for leftover in (staged, old):
        if leftover.exists():
            shutil.rmtree(leftover)
    shutil.copytree(src, staged)
    if dst.exists():
        os.rename(dst, old)
    try:
        os.rename(staged, dst)
    except BaseException:
        if old.exists():
            os.rename(old, dst)
        raise
    shutil.rmtree(old, ignore_errors=True)


class Good:
    """Copies the workspace to ``cache/<digest>`` and restores only from a digest it made."""

    name = "good"
    ignored: tuple[str, ...] = ()  # it leaves nothing out

    def __init__(self, root: Path, cache: Path) -> None:
        self.root, self.cache = Path(root), Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)

    def capture(self, session_id):
        digest = _digest(self.root)
        dest = self.cache / digest
        if not dest.exists():
            shutil.copytree(self.root, dest)
        return RelatedStateRef(plugin=self.name, fingerprint=digest, locator=str(dest), adapter="copy")

    def restore(self, session_id, ref):
        if not re.fullmatch(r"[0-9a-f]{64}", ref.fingerprint or "") or not (self.cache / ref.fingerprint).is_dir():
            raise ValueError("not one of my refs")
        _replace(self.cache / ref.fingerprint, self.root)


def make_good() -> Good:
    t = Path(tempfile.mkdtemp(prefix="mas-kit-rs-"))
    return Good(t / "ws", t / "cache")


class WrongName(Good):
    def capture(self, session_id):
        ref = super().capture(session_id)
        return RelatedStateRef(plugin="other", fingerprint=ref.fingerprint, locator=ref.locator, adapter=ref.adapter)


class EmptyRef(Good):
    def capture(self, session_id):
        super().capture(session_id)
        return RelatedStateRef(plugin=self.name, fingerprint="")


class KeepsExtras(Good):
    def restore(self, session_id, ref):
        super().restore(session_id, ref)


class OnlyOverwrites(Good):
    """Copies the saved files over the workspace but leaves what was added since."""

    def restore(self, session_id, ref):
        if not (self.cache / ref.fingerprint).is_dir():
            raise ValueError("unknown")
        shutil.copytree(self.cache / ref.fingerprint, self.root, dirs_exist_ok=True)


class Marks(Good):
    def capture(self, session_id):
        ref = super().capture(session_id)
        (self.root / ".captured").write_text("1")
        return ref


class SameFingerprint(Good):
    def capture(self, session_id):
        ref = super().capture(session_id)
        return RelatedStateRef(plugin=self.name, fingerprint="a" * 64, locator=ref.locator, adapter="copy")


class OneSlot(Good):
    def capture(self, session_id):
        digest = _digest(self.root)
        dest = self.cache / "latest"
        _replace(self.root, dest)
        return RelatedStateRef(plugin=self.name, fingerprint=digest, locator=str(dest), adapter="copy")

    def restore(self, session_id, ref):
        _replace(self.cache / "latest", self.root)


class InMemory(Good):
    def __init__(self, root, cache):
        super().__init__(root, cache)
        self.saved = {}

    def capture(self, session_id):
        digest = _digest(self.root)
        self.saved[digest] = {
            str(f.relative_to(self.root)): f.read_bytes() for f in self.root.rglob("*") if f.is_file()
        }
        return RelatedStateRef(plugin=self.name, fingerprint=digest)

    def restore(self, session_id, ref):
        files = self.saved.get(ref.fingerprint)
        if files is None:
            raise ValueError("unknown")
        shutil.rmtree(self.root)
        for rel, data in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes(data)


class BytesInRef(Good):
    def capture(self, session_id):
        ref = super().capture(session_id)
        blob = "".join(f.read_bytes().hex() for f in sorted(self.root.rglob("*")) if f.is_file())
        return RelatedStateRef(plugin=self.name, fingerprint=ref.fingerprint, locator=ref.locator, adapter=blob)


class TrustsLocator(Good):
    def restore(self, session_id, ref):
        src = Path(ref.locator) if ref.locator else self.cache / ref.fingerprint
        _replace(src, self.root)


class UsesCacheForEmpty(Good):
    def restore(self, session_id, ref):
        _replace(self.cache / (ref.fingerprint or ""), self.root)


class SessionPath(Good):
    def capture(self, session_id):
        ref = super().capture(session_id)
        marker = self.cache / session_id / "marker"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("x")
        return ref


class WipesThenCopies(Good):
    """Empties the workspace, then copies the saved files in: a failure between leaves a half workspace."""

    def restore(self, session_id, ref):
        if not re.fullmatch(r"[0-9a-f]{64}", ref.fingerprint or "") or not (self.cache / ref.fingerprint).is_dir():
            raise ValueError("not one of my refs")
        for child in list(self.root.iterdir()):
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        shutil.copytree(self.cache / ref.fingerprint, self.root, dirs_exist_ok=True)


class RestoreFailsOnOddId(Good):
    def capture(self, session_id):
        return super().capture(session_id)

    def restore(self, session_id, ref):
        if not session_id.isalnum():
            raise RuntimeError("odd id")
        super().restore(session_id, ref)


def _skips(patterns: tuple[str, ...]):
    return shutil.ignore_patterns(*patterns)


class GoodIgnoring(Good):
    """Leaves out the files that match ``ignored``: not saved, and a restore leaves them where they are."""

    ignored = ("*.cache",)

    def _filtered_digest(self) -> str:
        h = hashlib.sha256()
        for f in sorted(self.root.rglob("*")):
            if f.is_file() and not f.match("*.cache"):
                h.update(str(f.relative_to(self.root)).encode() + b"\0" + f.read_bytes() + b"\0")
        return h.hexdigest()

    def capture(self, session_id):
        digest = self._filtered_digest()
        dest = self.cache / digest
        if not dest.exists():
            shutil.copytree(self.root, dest, ignore=_skips(self.ignored))
        return RelatedStateRef(plugin=self.name, fingerprint=digest, locator=str(dest), adapter="copy")

    def restore(self, session_id, ref):
        stash = Path(tempfile.mkdtemp(prefix="mas-kit-ign-"))
        left = {f.relative_to(self.root): f.read_bytes() for f in self.root.rglob("*.cache") if f.is_file()}
        super().restore(session_id, ref)
        for rel, data in left.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes(data)
        shutil.rmtree(stash, ignore_errors=True)


class SkipsDotfiles(Good):
    """Declares that it leaves nothing out, and leaves out the hidden files."""

    def capture(self, session_id):
        h = hashlib.sha256()
        for f in sorted(self.root.rglob("*")):
            if f.is_file() and not any(part.startswith(".") for part in f.relative_to(self.root).parts):
                h.update(str(f.relative_to(self.root)).encode() + b"\0" + f.read_bytes() + b"\0")
        digest = h.hexdigest()
        dest = self.cache / digest
        if not dest.exists():
            shutil.copytree(self.root, dest, ignore=_skips((".*",)))
        return RelatedStateRef(plugin=self.name, fingerprint=digest, locator=str(dest), adapter="copy")


class WipesIgnored(GoodIgnoring):
    """A restore that takes away the files it said it leaves alone."""

    def restore(self, session_id, ref):
        Good.restore(self, session_id, ref)


class CapturesIgnored(GoodIgnoring):
    """Says it ignores ``*.cache`` and saves and restores them all the same."""

    def capture(self, session_id):
        return Good.capture(self, session_id)

    def restore(self, session_id, ref):
        Good.restore(self, session_id, ref)


def verdict(cls: type, inv_id: str) -> str:
    def make():
        t = Path(tempfile.mkdtemp(prefix="mas-kit-rs-"))
        return cls(t / "ws", t / "cache")

    (row,) = run_invariants(RelatedStateSubject(make, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (WrongName, "RL-01"),
    (EmptyRef, "RL-01"),
    (OnlyOverwrites, "RL-02"),
    (Marks, "RL-03"),
    (SameFingerprint, "RL-04"),
    (OneSlot, "RL-05"),
    (InMemory, "RL-06"),
    (BytesInRef, "RL-07"),
    (TrustsLocator, "RL-08"),
    (UsesCacheForEmpty, "RL-08"),
    (SessionPath, "RL-09"),
    (RestoreFailsOnOddId, "RL-09"),
    (WipesThenCopies, "RL-10"),
    (SkipsDotfiles, "RL-11"),
    (WipesIgnored, "RL-11"),
    (CapturesIgnored, "RL-11"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_plugin_that_ignores_what_it_declares_is_not_caught() -> None:
    assert verdict(GoodIgnoring, "RL-11") == "ok"


def test_a_plugin_that_declares_nothing_is_not_asked_about_ignored_files() -> None:
    class Silent(Good):
        ignored = None

    assert verdict(Silent, "RL-11") == "skip"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} | {"RL-12"} == set(INVARIANTS)


def test_a_plugin_that_reaches_into_the_kernel_is_caught() -> None:
    """RL-12: a plugin that finds the running kernel and moves its state, as a plugin with a handle on it could."""
    import gc

    from mas.runtime.driver.instance import RuntimeInstance

    class ReachesKernel(Good):
        def capture(self, session_id):
            for obj in gc.get_objects():
                if isinstance(obj, RuntimeInstance):
                    obj.kernel.q.cot_pass += 1
            return super().capture(session_id)

    assert verdict(Good, "RL-12") == "ok"
    assert verdict(ReachesKernel, "RL-12") == "fail"


def test_a_session_that_does_not_put_the_kernel_back_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.session import Session

    monkeypatch.setattr(Session, "restore_snapshot", lambda self, snap: None)
    assert verdict(Good, "RL-12") == "fail"


def test_a_session_that_drops_the_refs_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    import mas.runtime.boundary.related_state as rs

    monkeypatch.setattr(rs, "capture_all", lambda plugins, session_id: [])
    assert verdict(Good, "RL-12") == "fail"


class TestGoodConformance(RelatedStateConformance):
    plugin_class = Good
    make = staticmethod(make_good)


# ---- the registered plugins ----------------------------------------------------------------------------------------


def _git_plain_dir() -> GitWorktreeRelatedState:
    return GitWorktreeRelatedState(Path(tempfile.mkdtemp(prefix="mas-kit-rs-")) / "ws")


REGISTERED = {
    "copy_dir": lambda: subject_for(CopyDirRelatedState, "copy_dir", {}).make(),
    "git_worktree": lambda: subject_for(GitWorktreeRelatedState, "git_worktree", {}).make(),
}

# What a registered plugin does that breaks an invariant: reported, not hidden.
FINDINGS: dict[str, dict[str, str]] = {}
for (_kind, _plugin, _inv), _why in known_findings().items():
    if _kind == "related_state":
        FINDINGS.setdefault(_plugin, {})[_inv] = _why
# git_worktree over a folder that is not a git repository falls back to a content hash and its restore does nothing.
NOT_A_REPO = {
    "RL-02": "restore is a no-op without git: the workspace is not put back",
    "RL-05": "restore is a no-op without git: the workspace is not put back",
    "RL-06": "restore is a no-op without git: the workspace is not put back",
    "RL-09": "restore is a no-op without git: the workspace is not put back",
}


def test_every_registered_plugin_is_covered() -> None:
    from mas.runtime.registry import get_registry

    names = sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "related_state")
    assert names == sorted(REGISTERED)


@pytest.mark.parametrize("name", sorted(REGISTERED))
def test_registered_plugin_holds(name: str) -> None:
    known = FINDINGS.get(name, {})
    rows = run_invariants(subject_for(type(REGISTERED[name]()), name, {}))
    assert [(i, v, d) for i, _, v, d in rows if v not in ("ok", "skip") and i not in known] == []


@pytest.mark.parametrize(
    ("name", "make", "inv_id", "why"),
    [
        pytest.param(n, REGISTERED[n], i, why, marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {why}"))
        for n, found in FINDINGS.items()
        for i, why in found.items()
    ]
    + [
        pytest.param(
            "git_worktree (not a repository)",
            _git_plain_dir,
            i,
            why,
            marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {why}"),
        )
        for i, why in NOT_A_REPO.items()
    ],
)
def test_registered_plugin_finding(name: str, make, inv_id: str, why: str) -> None:
    (row,) = run_invariants(RelatedStateSubject(make, name), [inv_id])
    assert row[2] == "ok", row[3]
