#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The checkpoint store conformance kit.

A checkpoint store keeps the complete snapshot a session writes so a run can be restored or backtracked. What is
saved must come back as it was, whatever happens to the snapshot afterwards, and retention must keep what it says.

Run it from the command line, ``mas-ctl verify --plugin checkpoint_store memory``, or in pytest::

    class TestMyStore(CheckpointStoreConformance):
        plugin_class = MyStore

A store that needs a directory is given a fresh temporary one.
"""

from __future__ import annotations

import builtins
import copy
import errno
import io
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, probe_undeclared, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class CheckpointStoreSubject:
    make: Callable[..., Any]
    name: str

    def store(self) -> Any:
        """A fresh store; a disk store is given a fresh directory."""
        try:
            return self.make()
        except TypeError:
            return self.make(directory=Path(tempfile.mkdtemp(prefix="mas-kit-ckpt-")))


def _snap(n: int = 1) -> dict:
    return {"version": 2, "kernel": {"turn": n, "log": [{"k": "v", "n": [1, 2, {"x": None}]}]}, "extra": ["é", 1.5]}


def _body(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k in _snap()}


@invariant("CS-01", "What is saved comes back as it was saved, from the path save returned.")
def _roundtrip(s: CheckpointStoreSubject) -> None:
    st = s.store()
    snap = _snap()
    path = st.save(copy.deepcopy(snap), label="r1")
    assert _body(st.load_payload(path)) == snap, "the payload that comes back is not what was saved"


@invariant(
    "CS-02", "A saved snapshot does not change when the caller changes theirs, nor when a loaded one is changed."
)
def _isolated(s: CheckpointStoreSubject) -> None:
    st = s.store()
    snap = _snap()
    path = st.save(snap, label="iso")
    snap["kernel"]["turn"] = 999
    snap["kernel"]["log"].append("late")
    got = st.load_payload(path)
    got["kernel"]["log"].clear()
    assert _body(st.load_payload(path)) == _snap(), "a change outside the store reached what it keeps"


@invariant("CS-03", "Two saves with no label are two checkpoints: the second does not replace the first.")
def _distinct(s: CheckpointStoreSubject) -> None:
    st = s.store()
    p1, p2 = st.save(_snap(1)), st.save(_snap(2))
    assert p1 != p2, "two saves under one label without a label returned one path"
    assert _body(st.load_payload(p1)) == _snap(1), "the second save overwrote the first"
    assert _body(st.load_payload(p2)) == _snap(2)


@invariant("CS-04", "A path the store never returned is refused with a file error, not answered with data.")
def _unknown(s: CheckpointStoreSubject) -> None:
    st = s.store()
    try:
        got = st.load_payload(Path("never-saved.checkpoint.json"))
    except (FileNotFoundError, OSError):
        return
    except Exception as exc:
        raise AssertionError(f"an unknown path raised {type(exc).__name__}, not a file error") from exc
    raise AssertionError(f"an unknown path was answered with {got}")


@invariant("CS-05", "Retention keeps what its mode says: single keeps one, last_n keeps n, all keeps all.")
def _retain(s: CheckpointStoreSubject) -> None:
    for mode, n, kept in (("single", 1, 1), ("last_n", 2, 2), ("all", 0, 4)):
        st = s.store()
        for i in range(4):
            st.save(_snap(i), label=f"sess-{i}")
        before = set(st.list_checkpoints())
        st.retain("sess", mode, n)
        after = set(st.list_checkpoints())
        assert after <= before, f"{mode}: retention created a checkpoint"
        assert len(after) == kept, f"{mode}: {len(after)} checkpoints kept, expected {kept}"


@invariant("CS-06", "Retention for one session leaves the checkpoints of another session alone.")
def _retain_scoped(s: CheckpointStoreSubject) -> None:
    st = s.store()
    other = st.save(_snap(), label="aaa-1")
    for i in range(3):
        st.save(_snap(i), label=f"mine-{i}")
    st.retain("mine", "single", 1)
    assert other in set(st.list_checkpoints()), "retaining one session removed another session's checkpoint"
    assert _body(st.load_payload(other)) == _snap()


@invariant(
    "CS-07",
    "Its state lives in its place, not in the process: a second store over the same place reads what the first saved.",
)
def _shared_place(s: CheckpointStoreSubject) -> None:
    first = s.store()
    path = first.save(_snap(), label="shared")
    directory = first.directory
    second = s.make(directory=directory)
    assert _body(second.load_payload(path)) == _snap(), "a new store over the same directory cannot read the checkpoint"


class _Torn:
    """A file that takes half of what is written to it, then fails as a full disk does."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def write(self, data: Any) -> int:
        self._real.write(data[: len(data) // 2])
        self._real.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self) -> _Torn:
        return self

    def __exit__(self, *exc: Any) -> None:
        self._real.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


@contextmanager
def disk_fails_mid_write(directory: Path) -> Iterator[None]:
    """Every file opened for writing under ``directory`` takes half of its data, then the write fails."""
    real_open, root = io.open, str(Path(directory).resolve())

    def torn_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened = real_open(file, mode, *args, **kwargs)
        inside = isinstance(file, (str, bytes, os.PathLike)) and str(Path(os.fsdecode(file)).resolve()).startswith(root)
        return _Torn(opened) if inside and set(mode) & set("wax+") else opened

    io.open, builtins.open = torn_open, torn_open  # type: ignore[assignment]
    try:
        yield
    finally:
        io.open = builtins.open = real_open  # type: ignore[assignment]


def _poison(payload: dict) -> None:
    if payload.get("kernel", {}).get("turn") == 666:
        raise ValueError("the snapshot is refused")


def _readable(st: Any) -> dict:
    """Every checkpoint the store lists loads: a half-written one is a listed checkpoint nobody can read."""
    got = {}
    for path in st.list_checkpoints():
        try:
            got[path] = _body(st.load_payload(path))
        except Exception as exc:
            raise AssertionError(f"{path} is listed but cannot be read: {type(exc).__name__}: {exc}") from exc
    return got


def _still(st: Any, path: Path, expected: dict, why: str) -> None:
    try:
        got = _body(st.load_payload(path))
    except Exception as exc:
        raise AssertionError(f"{why}: the checkpoint saved before no longer loads ({type(exc).__name__})") from exc
    assert got == expected, f"{why}: the checkpoint saved before changed"


@invariant(
    "CS-08",
    "A save that fails leaves the checkpoints already saved readable and complete, and lists no half-written one.",
)
def _atomic(s: CheckpointStoreSubject) -> None:
    st = s.store()
    if hasattr(st, "payload_validator"):
        st.payload_validator = _poison
        old = st.save(_snap(1), label="atom")
        before = _readable(st)
        try:
            st.save(_snap(666), label="atom")
        except Exception:
            pass
        else:
            raise AssertionError("a snapshot the validator refused was saved")
        _still(st, old, _snap(1), "a refused save")
        assert _readable(st) == before, "a refused save changed what the store lists"
    st = s.store()
    directory = getattr(st, "directory", None)
    if directory is not None:
        old = st.save(_snap(1), label="atom")
        before = _readable(st)
        for label in ("atom", "fresh"):  # over the saved checkpoint, and as a new one
            with disk_fails_mid_write(directory):
                try:
                    st.save(_snap(2), label=label)
                except OSError:
                    pass
                else:
                    raise AssertionError("a write that failed was reported as a save")
            _still(st, old, _snap(1), f"a save of {label!r} whose write failed")
            assert _readable(st) == before, f"a save of {label!r} that failed left a half-written checkpoint listed"


@invariant("CS-09", "It adds nothing of its own to a snapshot: the process environment never reaches a checkpoint.")
def _adds_no_secret(s: CheckpointStoreSubject) -> None:
    canary = "sk-kit-canary-4f9c2a71"
    previous = os.environ.get("MAS_KIT_CANARY")
    os.environ["MAS_KIT_CANARY"] = canary
    try:
        st = s.store()
        path = st.save(_snap(), label="env")
        assert canary not in repr(st.load_payload(path)), "the process environment is in the checkpoint it loads"
        directory = getattr(st, "directory", None)
        for file in sorted(Path(directory).rglob("*")) if directory is not None else ():
            if file.is_file():
                assert canary.encode() not in file.read_bytes(), f"the process environment is written to {file.name}"
    finally:
        if previous is None:
            os.environ.pop("MAS_KIT_CANARY", None)
        else:
            os.environ["MAS_KIT_CANARY"] = previous


def _kernel_world() -> Any:
    """The scripted world of the design pattern kit: a real kernel under the ReAct pattern, a simulated model."""
    from mas.library.standard.plugins.design_patterns.react import ReactPlugin
    from mas.testkit.contracts import design_pattern_world as world

    return world, world.Subject(ReactPlugin, "react", {"communication": {"peers": ["b", "c"]}})


def _session(inst: Any, turn: int, manifest: dict | None = None) -> Any:
    """A real session over the kernel instance, as the lab writes a checkpoint of it."""
    from types import SimpleNamespace

    from mas.runtime.boundary.context.working_memory_registry import WorkingMemoryRegistry
    from mas.runtime.session import ManifestRef, Session, SessionLineage

    return Session(
        session_id="kit-session",
        instance=inst,
        controller=SimpleNamespace(_turn=turn, agent_id="a", restore_turn=lambda n: None),
        working_memory=WorkingMemoryRegistry(),
        lineage=SessionLineage(session_id="kit-session"),
        manifest_ref=ManifestRef.from_content(manifest or {"name": "a", "spec": {}}),
    )


@invariant(
    "CS-10",
    "A run saved through the store by a real session, restored into a new kernel and continued, ends as the run that "
    "was never interrupted: the same calls, replies and state, whatever the turn it was saved after.",
)
def _resume_equals_uninterrupted(s: CheckpointStoreSubject) -> None:
    world, subject = _kernel_world()
    turns = ["one", "two", "three", "four"]

    def finish(inst: Any, start: int) -> tuple[list[list[str]], list[list[str]], dict]:
        calls: list[list[str]] = []
        replies: list[list[str]] = []
        for i in range(start, len(turns)):
            inst.driver.engine.reset_turn_state()
            trace = inst.run_user_text(turns[i], turn_id=f"u{i}")
            calls.append(world.ops(trace))
            replies.append([r.content for r in trace.client_responses])
        return calls, replies, inst.snapshot()

    expected = finish(world.instance(subject), 0)
    for cut in range(1, len(turns)):
        first = world.instance(subject)
        for i in range(cut):
            first.driver.engine.reset_turn_state()
            first.run_user_text(turns[i], turn_id=f"u{i}")
        st = s.store()
        path = _session(first, cut).checkpoint(st, label=f"cut-{cut}")
        directory = getattr(st, "directory", None)
        reopened = s.make(directory=directory) if directory is not None else st  # a new store over the same place
        resumed = world.instance(subject)
        resumed.load_checkpoint(reopened.load_payload(path)["kernel"])
        calls, replies, state = finish(resumed, cut)
        assert calls == expected[0][cut:], f"saved after turn {cut}: the calls were {calls}, not {expected[0][cut:]}"
        assert replies == expected[1][cut:], f"saved after turn {cut}: the replies differ from the uninterrupted run"
        assert state == expected[2], (
            f"saved after turn {cut}: the final kernel state differs from the uninterrupted run"
        )


@invariant(
    "CS-11",
    "A checkpoint a real session writes holds no secret value: a value revealed during the run, or in the "
    "environment, is in nothing the store keeps, and the references in the manifest are kept as references.",
)
def _no_secret_in_snapshot(s: CheckpointStoreSubject) -> None:
    from mas.runtime.secrets.errors import SecretMissing
    from mas.runtime.secrets.ref import SecretRef
    from mas.runtime.secrets.resolver import SecretResolver
    from mas.runtime.secrets.value import SecretValue

    canary = "sk-kit-session-canary-71d0c4"
    env_canary = "sk-kit-env-canary-3b8e19"

    class Held:
        def get(self, ref: SecretRef) -> SecretValue:
            if ref.name != "kit-key":
                raise SecretMissing(ref)
            return SecretValue(canary, name=ref.name)

        def describe(self, ref: SecretRef) -> Any:
            raise NotImplementedError

        def change_token(self, ref: SecretRef) -> Any:
            return 1

    resolver = SecretResolver(Held())
    revealed: list[int] = []
    world, subject = _kernel_world()

    class UsesSecret(world.Engine):
        async def ainvoke(self, io: Any) -> Any:
            if io.op != "LLM_CALL":  # the tool uses its key at the point of use, and answers without it
                revealed.append(len(resolver.reveal(SecretRef("kit-key"))))
            return await super().ainvoke(io)

    manifest = {
        "name": "a",
        "spec": {"llm": {"api_key": {"secret": "kit-key"}, "headers": {"x": {"secret": "kit-key"}}}},
    }
    previous = os.environ.get("MAS_KIT_ENV_SECRET")
    os.environ["MAS_KIT_ENV_SECRET"] = env_canary
    try:
        inst = world.instance(subject, engine=UsesSecret())
        inst.run_user_text("use the key")
        assert revealed, "the scenario never revealed the secret"
        st = s.store()
        path = _session(inst, 1, manifest).checkpoint(st, label="secret")
        kept = st.load_payload(path)
        text = repr(kept)
        for what, value in (("a revealed secret", canary), ("the environment", env_canary)):
            assert value not in text, f"{what} is in the checkpoint the store returns"
        assert kept["manifest"]["content"]["spec"]["llm"]["api_key"] == {"secret": "kit-key"}, (
            "the reference in the manifest did not come back as a reference"
        )
        directory = getattr(st, "directory", None)
        for file in sorted(Path(directory).rglob("*")) if directory is not None else ():
            if file.is_file():
                data = file.read_bytes()
                assert canary.encode() not in data and env_canary.encode() not in data, (
                    f"a secret value is written to {file.name}"
                )
    finally:
        if previous is None:
            os.environ.pop("MAS_KIT_ENV_SECRET", None)
        else:
            os.environ["MAS_KIT_ENV_SECRET"] = previous


@invariant(
    "CS-12",
    "A state API the store did not declare (state.save, state.restore) is refused by the host with a typed error and "
    "one trace event, and the store is not reached: nothing is written and nothing is read.",
)
def _undeclared_state_api_refused(s: CheckpointStoreSubject) -> None:
    from unittest import mock

    from mas.runtime.boundary import apis
    from mas.runtime.boundary.apis import ApiNotDeclared, declared_uses
    from mas.runtime.state import checkpoint_api

    st = s.store()
    cls = type(st)
    path = st.save(_snap(), label="gate")
    for declared_set in (declared_uses(cls, "checkpoint_store"), frozenset()):
        bad = probe_undeclared(
            "checkpoint_store",
            cls.__name__,
            declared_set,
            checkpoint_api.store_doors(st),
            args={"state.save": ((_snap(2),), {"label": "gate"}), "state.restore": ((path,), {})},
            probe=lambda: sorted(map(str, st.list_checkpoints())),
        )
        assert not bad, "; ".join(bad)

    for declares, refused in (
        (frozenset({"state.restore"}), "state.save"),
        (frozenset({"state.save"}), "state.restore"),
    ):
        # the same store over the same place, declaring only what is listed
        other = object.__new__(type("Declares", (cls,), {"USES": declares}))
        other.__dict__.update(st.__dict__)
        events: list[dict[str, Any]] = []
        listed = sorted(map(str, other.list_checkpoints()))
        with mock.patch.object(apis, "_emit", events.append):
            try:
                if refused == "state.save":
                    checkpoint_api.save(other, _snap(3), label="refused")
                else:
                    checkpoint_api.restore(other, path)
            except ApiNotDeclared as exc:
                assert exc.api == refused, f"the host refused {exc.api}, not {refused}"
            else:
                raise AssertionError(f"{refused} was not declared and the host went through with it")
        assert [e.get("api") for e in events] == [refused], f"the host traced {[e.get('api') for e in events]}"
        assert sorted(map(str, other.list_checkpoints())) == listed, f"the refusal of {refused} moved the store"


def declared(subject: CheckpointStoreSubject) -> set[str]:
    """The optional features the store declares, by what it exposes: a ``directory`` it keeps its checkpoints in and a
    ``payload_validator`` it runs before a save."""
    st = subject.store()
    found = set()
    if getattr(st, "directory", None) is not None:
        found |= {"directory", "save_can_fail"}
    if hasattr(st, "payload_validator"):
        found.add("save_can_fail")
    return found


def run_invariants(subject: CheckpointStoreSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("checkpoint_store", declared(subject)))


class CheckpointStoreConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def _subject(self) -> CheckpointStoreSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return CheckpointStoreSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("checkpoint_store", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
