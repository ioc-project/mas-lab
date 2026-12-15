#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The related state conformance kit.

A related state plugin keeps the world a session works in (the files of its workspace) beside the checkpoint, which
holds only a small pointer to it: ``capture(session_id)`` returns a ``RelatedStateRef`` and ``restore(session_id,
ref)`` puts the workspace back as it was when the ref was made. The checkpoint stores the ref, not the bytes, so the
ref must stay small and survive being written as JSON; restoring must bring the workspace back exactly, whatever
happened to it since and in whatever order refs are restored; and a ref is read from a checkpoint file, so one the
plugin did not make must never be allowed to replace the workspace with something else.

The workspace is the plugin's ``root`` attribute, and ``cache`` (when it has one) is where it keeps copies; the kit
fills ``root`` with files, so give it a directory of its own.

A plugin may declare ``ignored``, the path-part globs it leaves out of a capture (``()`` when it leaves out nothing);
the kit then checks that it leaves out those and only those. One that declares nothing is not asked.

Run it from the command line, ``mas-ctl verify --plugin related_state copy_dir``, or in pytest::

    class TestMyState(RelatedStateConformance):
        plugin_class = MyState
"""

from __future__ import annotations

import atexit
import inspect
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.runtime.boundary.related_state import RelatedStateRef
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()

SESSION = "kit-session"


@dataclass
class RelatedStateSubject:
    make: Callable[[], Any]
    name: str
    reopen: Callable[[Any], Any] | None = None
    """A new plugin over the same workspace and store as the one given; the default rebuilds it from its attributes."""

    def plugin(self) -> Any:
        p = self.make()
        if getattr(p, "root", None) is None:
            raise NotChecked("the plugin has no root: the kit cannot fill its workspace")
        Path(p.root).mkdir(parents=True, exist_ok=True)
        return p

    def again(self, p: Any) -> Any:
        if self.reopen is not None:
            return self.reopen(p)
        args = {}
        for pname, param in inspect.signature(type(p).__init__).parameters.items():
            if pname == "self" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            if not hasattr(p, pname):
                raise NotChecked(f"cannot build a second plugin over the same place: no attribute {pname!r}")
            args[pname] = getattr(p, pname)
        return type(p)(**args)


_STATE_A = {
    "a.txt": b"alpha",
    "sub/b.bin": bytes(range(256)),
    "sub/deep/c.txt": "é日本\n".encode(),
    ".hidden": b"h",
    "empty.txt": b"",
}
_STATE_B = {"a.txt": b"alpha, edited", "new.txt": b"new", "newdir/x/y.txt": b"y", ".hidden": b"h"}
_STATE_C = {"only.txt": b"c"}


def _set(p: Any, files: dict[str, bytes]) -> None:
    """Make the workspace hold exactly *files*."""
    root = Path(p.root)
    for child in list(root.iterdir()) if root.exists() else []:
        if child.name == ".git":
            continue
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for rel, data in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)


def _tree(p: Any) -> dict[str, bytes]:
    root = Path(p.root)
    return {
        str(f.relative_to(root)): f.read_bytes()
        for f in sorted(root.rglob("*"))
        if f.is_file() and ".git" not in f.relative_to(root).parts
    }


def _names(files: dict[str, bytes]) -> str:
    return f"{len(files)} file(s) {sorted(files)[:4]}"


def _diff(got: dict[str, bytes], want: dict[str, bytes]) -> str:
    missing, extra = sorted(set(want) - set(got)), sorted(set(got) - set(want))
    changed = sorted(k for k in set(want) & set(got) if want[k] != got[k])
    parts = [
        f"{label} {items[:3]}"
        for label, items in (("missing", missing), ("extra", extra), ("changed", changed))
        if items
    ]
    return "; ".join(parts)


@invariant(
    "RL-01",
    "A capture is a ref that names its plugin, points at something, and is the same after a round trip through JSON.",
)
def _ref(s: RelatedStateSubject) -> None:
    p = s.plugin()
    assert isinstance(getattr(p, "name", None), str) and p.name, (
        "the plugin has no name: refs are routed to a plugin by name"
    )
    _set(p, _STATE_A)
    ref = p.capture(SESSION)
    assert isinstance(ref, RelatedStateRef), f"capture returned a {type(ref).__name__}, not a RelatedStateRef"
    assert ref.plugin == p.name, (
        f"the ref names the plugin {ref.plugin!r}, not {p.name!r}: restore would never be routed to it"
    )
    assert ref.fingerprint or ref.locator, "the ref of a workspace with files points at nothing: the kernel drops it"
    wire = json.loads(json.dumps(ref.as_payload()))
    assert RelatedStateRef.from_payload(wire) == ref, (
        "the ref is not the same after a round trip through its JSON payload"
    )


@invariant(
    "RL-02",
    "Restore puts the workspace back exactly as the ref saw it: edits undone, deleted files back, added files gone, again and again.",  # noqa: E501
)
def _restore(s: RelatedStateSubject) -> None:
    p = s.plugin()
    for label, saved, then in (
        ("files, then different files", _STATE_A, _STATE_B),
        ("files, then nothing", _STATE_A, {}),
        ("nothing, then files", {}, _STATE_C),
        ("files, then one byte changed", _STATE_A, {**_STATE_A, "a.txt": b"alphA"}),
    ):
        _set(p, saved)
        ref = p.capture(SESSION)
        _set(p, then)
        p.restore(SESSION, ref)
        assert not (why := _diff(_tree(p), saved)), f"{label}: after restore {why}"
        p.restore(SESSION, ref)
        assert not (why := _diff(_tree(p), saved)), f"{label}: restoring twice changed it: {why}"


@invariant("RL-03", "Capturing leaves the workspace as it was.")
def _capture_pure(s: RelatedStateSubject) -> None:
    p = s.plugin()
    for files in (_STATE_A, _STATE_B, {}):
        _set(p, files)
        before = _tree(p)
        p.capture(SESSION)
        p.capture(SESSION)
        assert not (why := _diff(_tree(p), before)), f"capture changed the workspace: {why}"


@invariant("RL-04", "Different workspaces give different fingerprints, so a checkpoint can tell them apart.")
def _fingerprints(s: RelatedStateSubject) -> None:
    p = s.plugin()
    seen: dict[str, str] = {}
    for label, files in (
        ("A", _STATE_A),
        ("B", _STATE_B),
        ("C", _STATE_C),
        ("A with one byte changed", {**_STATE_A, "a.txt": b"alphA"}),
    ):
        _set(p, files)
        ref = p.capture(SESSION)
        key = ref.fingerprint or ref.locator
        assert key not in seen, f"workspace {label} and workspace {seen[key]} have the same fingerprint"
        seen[key] = label


@invariant("RL-05", "Refs coexist: a later capture does not overwrite an earlier one, and refs restore in any order.")
def _coexist(s: RelatedStateSubject) -> None:
    p = s.plugin()
    states = {"A": _STATE_A, "B": _STATE_B, "C": _STATE_C}
    refs = {}
    for label, files in states.items():
        _set(p, files)
        refs[label] = p.capture(SESSION)
    for label in ("A", "C", "B", "A", "B", "C"):
        p.restore(SESSION, refs[label])
        assert not (why := _diff(_tree(p), states[label])), f"restoring {label} after the others: {why}"


@invariant(
    "RL-06",
    "What it keeps lives in its place, not in the process: a second plugin over the same place restores a ref the first made.",  # noqa: E501
)
def _durable(s: RelatedStateSubject) -> None:
    p = s.plugin()
    _set(p, _STATE_A)
    ref = p.capture(SESSION)
    _set(p, _STATE_B)
    q = s.again(p)
    q.restore(SESSION, ref)
    assert not (why := _diff(_tree(q), _STATE_A)), f"a new plugin over the same place restored wrongly: {why}"


@invariant("RL-07", "The ref stays small however large the workspace: files are not put in the checkpoint.")
def _small(s: RelatedStateSubject) -> None:
    p = s.plugin()
    _set(p, {f"big{i}.bin": bytes([i]) * 100_000 for i in range(4)} | {f"d/f{i}.txt": b"x" for i in range(200)})
    size = len(json.dumps(RelatedStateRef.as_payload(p.capture(SESSION))))
    assert size < 2048, f"the ref of a 400 KB workspace is {size} bytes of JSON"


_DECOY = "decoy"


@invariant(
    "RL-08",
    "A ref it did not make never replaces the workspace: an empty, unknown or foreign one is refused or ignored, and the workspace stays.",  # noqa: E501
)
def _foreign(s: RelatedStateSubject) -> None:
    p = s.plugin()
    decoy = Path(p.root).parent / _DECOY
    shutil.rmtree(decoy, ignore_errors=True)
    decoy.mkdir()
    (decoy / "evil.txt").write_bytes(b"not yours")
    name = p.name
    refs = {
        "no fingerprint, no locator": RelatedStateRef(plugin=name, fingerprint=""),
        "an unknown fingerprint": RelatedStateRef(plugin=name, fingerprint="0" * 40, adapter="git"),
        "an unknown fingerprint, copy adapter": RelatedStateRef(plugin=name, fingerprint="f" * 64, adapter="copy_dir"),
        "a fingerprint that is not hex": RelatedStateRef(plugin=name, fingerprint="../../etc", adapter=""),
        "a locator that is not its own": RelatedStateRef(
            plugin=name, fingerprint="f" * 64, locator=str(decoy), adapter="copy_dir"
        ),
        "only a locator, elsewhere": RelatedStateRef(plugin=name, fingerprint="", locator=str(decoy)),
        "another plugin's ref": RelatedStateRef(
            plugin="someone-else", fingerprint="1" * 40, locator=str(decoy), adapter="git"
        ),
    }
    try:
        for label, ref in refs.items():
            _set(p, _STATE_A)
            try:
                p.restore(SESSION, ref)
            except Exception:  # noqa: BLE001  (refusing is allowed)
                pass
            assert not (why := _diff(_tree(p), _STATE_A)), f"{label}: the workspace was replaced ({why})"
    finally:
        shutil.rmtree(decoy, ignore_errors=True)


def _outside(p: Any) -> dict[str, bytes]:
    """Everything beside the workspace and the plugin's own store."""
    root = Path(p.root).resolve()
    skip = [root] + ([Path(p.cache).resolve()] if getattr(p, "cache", None) else [])
    parent = root.parent
    out = {}
    for f in sorted(parent.rglob("*")):
        r = f.resolve()
        if f.is_file() and not any(r == k or k in r.parents for k in skip):
            out[str(f.relative_to(parent))] = f.read_bytes()
    return out


@invariant(
    "RL-09",
    "Whatever the session id, it writes nothing outside its workspace and its store, and what it captured it can restore.",  # noqa: E501
)
def _session_ids(s: RelatedStateSubject) -> None:
    p = s.plugin()
    hostile = [
        "../../../escape",
        "a/b/c",
        "..",
        "",
        " ",
        "é日本",
        "x" * 300,
        "refs/heads/main",
        "a..b",
        "-rf",
        "a b\nc",
        "~",
        "$(id)",
    ]
    for sid in hostile:
        _set(p, _STATE_A)
        before = _outside(p)
        try:
            ref = p.capture(sid)
        except Exception:  # noqa: BLE001  (refusing an id is allowed)
            ref = None
        assert _outside(p) == before, f"session id {sid!r}: files appeared outside the workspace and the store"
        assert not (why := _diff(_tree(p), _STATE_A)), f"session id {sid!r}: capture changed the workspace ({why})"
        if ref is not None:
            _set(p, _STATE_B)
            try:
                p.restore(sid, ref)
            except Exception as exc:
                raise AssertionError(
                    f"session id {sid!r}: captured, but restore raised {type(exc).__name__}: {exc}"
                ) from exc
            assert not (why := _diff(_tree(p), _STATE_A)), f"session id {sid!r}: restore after capture gave {why}"
            assert _outside(p) == before, f"session id {sid!r}: restore wrote outside the workspace and the store"


class _Fault:
    """Makes the n-th filesystem or process call fail with an OSError, once; counts the calls it saw."""

    _NAMES = (
        ("os", ("replace", "rename", "unlink", "remove", "rmdir", "mkdir", "makedirs", "symlink", "link")),
        ("shutil", ("copy", "copy2", "copyfile", "copytree", "rmtree", "move")),
    )

    def __init__(self, fail_at: int | None) -> None:
        self.fail_at, self.calls, self._undo = fail_at, 0, []

    def _tick(self, what: str) -> None:
        self.calls += 1
        if self.fail_at == self.calls:
            raise OSError(5, f"injected failure at call {self.calls} ({what})")

    def _wrap(self, owner: Any, attr: str, label: str, only_writes: bool = False) -> None:
        real = getattr(owner, attr)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if not only_writes or self._writes(args, kwargs):
                self._tick(label)
            return real(*args, **kwargs)

        self._undo.append((owner, attr, real))
        setattr(owner, attr, wrapper)

    @staticmethod
    def _writes(args: tuple, kwargs: dict) -> bool:
        mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
        return isinstance(mode, str) and any(c in mode for c in "wax+")

    def __enter__(self) -> _Fault:
        import builtins
        import io
        import subprocess

        mods = {"os": os, "shutil": shutil}
        for modname, names in self._NAMES:
            for name in names:
                if hasattr(mods[modname], name):
                    self._wrap(mods[modname], name, f"{modname}.{name}")
        self._wrap(builtins, "open", "open", only_writes=True)
        self._wrap(io, "open", "open", only_writes=True)
        fault = self
        real_popen = subprocess.Popen

        class _Popen(real_popen):  # type: ignore[misc,valid-type]
            def __init__(self, *a: Any, **kw: Any) -> None:
                fault._tick("subprocess")
                super().__init__(*a, **kw)

        self._undo.append((subprocess, "Popen", real_popen))
        subprocess.Popen = _Popen  # type: ignore[misc]
        return self

    def __exit__(self, *exc: Any) -> None:
        for owner, attr, real in reversed(self._undo):
            setattr(owner, attr, real)


@invariant(
    "RL-10",
    "A restore that fails part-way (any one file or process call failing) leaves the workspace as it was or as "
    "saved, never half of each, and a second restore finishes the job.",
)
def _atomic_restore(s: RelatedStateSubject) -> None:
    p = s.plugin()
    _set(p, _STATE_A)
    ref = p.capture(SESSION)
    _set(p, _STATE_B)
    with _Fault(None) as counted:
        p.restore(SESSION, ref)
    total, done = counted.calls, _tree(p)  # what an undisturbed restore leaves is "as saved" here
    if total == 0:
        raise NotChecked("restore makes no file or process call the kit can fail")
    step = max(1, total // 40)
    points = sorted({*range(1, total + 1, step), total})
    for k in points:
        _set(p, _STATE_B)
        raised: Exception | None = None
        try:
            with _Fault(k):
                p.restore(SESSION, ref)
        except Exception as exc:  # noqa: BLE001  (a restore may refuse; what is left behind is what matters)
            raised = exc
        left = _tree(p)
        if _diff(left, _STATE_B) and _diff(left, done):
            raise AssertionError(
                f"call {k} of {total} failed ({type(raised).__name__ if raised else 'swallowed'}): the workspace is "
                f"neither as before ({_diff(left, _STATE_B)}) nor as saved ({_diff(left, done)})"
            )
        try:
            p.restore(SESSION, ref)
        except Exception as exc:
            raise AssertionError(
                f"call {k} of {total} failed, and restoring again raised {type(exc).__name__}: {exc}"
            ) from exc
        assert not (why := _diff(_tree(p), done)), (
            f"call {k} of {total} failed; restoring again did not give the saved workspace: {why}"
        )


def _fresh_root() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="mas-kit-rs-"))
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    return tmp


_LOOKS_IGNORED = {
    ".gitignore": b"*.log\n",
    "build.log": b"log",
    "__pycache__/m.pyc": b"\x00pyc",
    "node_modules/m.js": b"js",
    ".env": b"K=v",
    "dist/out.bin": b"\x01\x02",
}


def _is_ignored(rel: str, patterns: tuple[str, ...]) -> bool:
    from fnmatch import fnmatch

    return any(fnmatch(part, pat) for part in Path(rel).parts for pat in patterns)


@invariant(
    "RL-11",
    "What it leaves out is what it declares: a plugin that declares ``ignored`` (path-part globs; empty means "
    "nothing) captures and restores every other file, hidden and build-looking ones included, and a restore leaves "
    "the files it declared ignored exactly where they were.",
)
def _ignored_files(s: RelatedStateSubject) -> None:
    from fnmatch import fnmatchcase  # noqa: F401  (the globs are fnmatch's)

    p = s.plugin()
    declared = getattr(p, "ignored", None)
    if declared is None:
        raise NotChecked("the plugin declares no ignored files: it promises nothing about them")
    assert isinstance(declared, (tuple, list)) and all(isinstance(x, str) and x for x in declared), (
        f"ignored is {declared!r}, not a sequence of non-empty globs"
    )
    patterns = tuple(declared)
    sample = [pat.replace("*", "kit").replace("?", "k") for pat in patterns]
    left_out = {name: b"ignored-0" for name in sample} | {f"{name}/inner.txt": b"ignored-0" for name in sample}
    kept = dict(_STATE_A) | {k: v for k, v in _LOOKS_IGNORED.items() if not _is_ignored(k, patterns)}
    for name in list(left_out):
        assert _is_ignored(name, patterns), f"the sample {name!r} does not match the declared globs {patterns}"

    def write_all(keep: dict[str, bytes], out: dict[str, bytes]) -> None:
        _set(p, keep)
        for rel, data in out.items():
            f = Path(p.root) / rel
            if f.parent.is_file():  # a sample that is both a file and a directory name: the directory goes
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            if not f.exists():
                f.write_bytes(data)

    write_all(kept, left_out)
    ref = p.capture(SESSION)
    changed = {**{k: b"edited" for k in kept if k in _LOOKS_IGNORED}, "extra.txt": b"x"}
    write_all(changed, {name: b"ignored-1" for name in left_out})
    after_edit = {rel: (Path(p.root) / rel).read_bytes() for rel in left_out if (Path(p.root) / rel).is_file()}
    p.restore(SESSION, ref)
    got = _tree(p)
    for rel in after_edit:  # the ignored files stay as the edit left them
        assert (Path(p.root) / rel).is_file() and (Path(p.root) / rel).read_bytes() == after_edit[rel], (
            f"the ignored file {rel!r} was changed or removed by the restore"
        )
    got_kept = {k: v for k, v in got.items() if not _is_ignored(k, patterns)}
    assert not (why := _diff(got_kept, kept)), f"after restore the files that are not ignored differ: {why}"


@invariant(
    "RL-12",
    "It touches no kernel state: under a real session, a capture and a restore through the session leave the "
    "kernel as the snapshot recorded it and the snapshot holds only small refs; the plugin alone does not move it.",
)
def _kernel_untouched(s: RelatedStateSubject) -> None:
    from types import SimpleNamespace

    from mas.library.standard.plugins.design_patterns.react import ReactPlugin
    from mas.runtime.boundary.context.working_memory_registry import WorkingMemoryRegistry
    from mas.runtime.session import ManifestRef, Session, SessionLineage
    from mas.testkit.contracts import design_pattern_world as world

    p = s.plugin()
    inst = world.instance(world.Subject(ReactPlugin, "react", {"communication": {"peers": ["b", "c"]}}))
    session = Session(
        session_id=SESSION,
        instance=inst,
        controller=SimpleNamespace(_turn=1, agent_id="a", restore_turn=lambda n: None),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id=SESSION),
        manifest_ref=ManifestRef.from_content({"name": "a", "spec": {}}),
        related_state=[p],
    )
    _set(p, _STATE_A)
    inst.run_user_text("one")
    before = inst.snapshot()
    snap = session.take_snapshot(label="kit")
    assert inst.snapshot() == before, "taking a snapshot with the plugin attached changed the kernel state"
    assert snap.related, "the snapshot holds no ref of the plugin"
    assert all(isinstance(r, RelatedStateRef) for r in snap.related), "the snapshot holds more than refs"
    for r in snap.related:
        assert len(json.dumps(r.as_payload())) < 2048, "a ref in the snapshot is not small"
    inst.driver.engine.reset_turn_state()
    inst.run_user_text("two", turn_id="u2")
    _set(p, _STATE_B)
    session.restore_snapshot(snap)
    assert inst.snapshot() == before, "after the restore the kernel is not as the snapshot recorded it"
    p.capture(SESSION)
    p.restore(SESSION, snap.related[0])
    assert inst.snapshot() == before, "a capture and a restore of the plugin alone changed the kernel state"


def subject_for(cls: type, plugin_name: str, params: dict) -> RelatedStateSubject:
    """The subject of a registered plugin: a workspace (a git repository for the git one) and a cache, new each time."""
    import subprocess

    def make() -> Any:
        tmp = _fresh_root()
        if plugin_name == "copy_dir":
            return cls(tmp / "ws", tmp / "cache", **params)
        if plugin_name == "git_worktree":
            from mas.runtime import hostenv

            if not hostenv.installed():  # git is run with the host's environment, which a check run has not installed
                hostenv.install(os.environ)
            (tmp / "ws").mkdir()
            subprocess.run(["git", "init", "-q", str(tmp / "ws")], check=True)
            return cls(tmp / "ws", **params)
        raise NotChecked(f"{plugin_name} is not built by the kit: it needs a workspace the kit cannot make")

    return RelatedStateSubject(make, plugin_name)


def run_invariants(subject: RelatedStateSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class RelatedStateConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` and ``make`` (a function building a plugin over a fresh directory)."""  # noqa: E501

    plugin_class: type | None = None
    plugin_name: str | None = None
    make: Callable[[], Any] | None = None

    def _subject(self) -> RelatedStateSubject:
        factory = type(self).__dict__.get("make") or self.plugin_class
        assert factory is not None, "set make or plugin_class"
        return RelatedStateSubject(factory, self.plugin_name or getattr(self.plugin_class, "__name__", "related_state"))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
