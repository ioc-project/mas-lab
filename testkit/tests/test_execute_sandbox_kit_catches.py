#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The execute_sandbox kit is mutation-tested: each broken sandbox turns its invariant red; registered ones pass."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import weakref
from pathlib import Path
from unittest import mock

import pytest
from mas.runtime import hostenv
from mas.runtime.registry import get_registry
from mas.testkit.certify import known_findings
from mas.testkit.contracts.execute_sandbox import (
    INVARIANTS,
    ExecuteSandboxConformance,
    ExecuteSandboxSubject,
    run_invariants,
    subject_for,
)


@pytest.fixture(autouse=True)
def _keep_the_host(tmp_path_factory, monkeypatch):
    """A broken sandbox must not leave this test process in another directory or with another environment."""
    host = tmp_path_factory.mktemp("host")
    monkeypatch.chdir(host)
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)
    os.chdir(host)


_JAILED: list[Path] = []  # the places whose bodies may write only inside them: set while such a body runs


def _jail(event: str, args: tuple) -> None:
    """An audit hook: a file opened for writing outside a jailed place is refused (inert with no jailed body)."""
    if event != "open" or not _JAILED:
        return
    path, _mode, flags = args
    if not isinstance(flags, int) or not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
        return
    if isinstance(path, int):
        return
    target = Path(os.path.realpath(os.fsdecode(path)))
    if not any(target == place or place in target.parents for place in _JAILED) and target.suffix != ".pyc":
        raise PermissionError(f"the sandbox does not let a body write {target}")


sys.addaudithook(_jail)


@contextlib.contextmanager
def jailed(place: Path):
    _JAILED.append(Path(os.path.realpath(place)))
    try:
        yield
    finally:
        _JAILED.pop()


class Good:
    """The workdir idea, with calls that run at once taking turns, and a body that may write only in the place."""

    name = "good"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _enter(self) -> str:
        previous = os.getcwd()
        os.chdir(self.root)
        return previous

    def run(self, fn, *, tool_name: str = ""):
        previous = self._enter()
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}), jailed(self.root):
                return fn()
        finally:
            os.chdir(previous)

    async def arun(self, fn, *, tool_name: str = ""):
        lock = self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with lock:
            previous = self._enter()
            try:
                with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}), jailed(self.root):
                    return await fn()
            finally:
                os.chdir(previous)


class Confined(Good):
    """Good, and a sandbox that also keeps a body off the network and off other processes, and holds it to limits."""

    confines_network = True
    confines_processes = True
    limits = {"timeout_s": 0.3, "max_memory_bytes": 20_000_000}
    keep_off_network = True
    keep_off_processes = True
    hold_time = True
    hold_memory = True

    def _confine(self):
        stack = contextlib.ExitStack()
        if self.keep_off_network:
            for name in ("connect", "connect_ex"):
                stack.enter_context(mock.patch.object(socket.socket, name, _refuse))
        if self.keep_off_processes:
            stack.enter_context(mock.patch.object(os, "kill", _refuse))
        return stack

    def _sync_limited(self, fn):
        import contextvars
        import threading
        import tracemalloc

        out: dict = {}
        ctx = contextvars.copy_context()

        def body():
            try:
                out["value"] = ctx.run(fn)
            except BaseException as exc:  # noqa: BLE001
                out["error"] = exc

        was = tracemalloc.is_tracing()
        if not was and self.hold_memory:
            tracemalloc.start()
        tracemalloc.reset_peak() if tracemalloc.is_tracing() else None
        thread = threading.Thread(target=body, daemon=True)
        with self._confine():
            thread.start()
            thread.join(self.limits["timeout_s"] if self.hold_time else None)
            if thread.is_alive():
                raise TimeoutError("the body ran over the time limit")
        peak = tracemalloc.get_traced_memory()[1] if tracemalloc.is_tracing() else 0
        if not was and tracemalloc.is_tracing():
            tracemalloc.stop()
        if self.hold_memory and peak > self.limits["max_memory_bytes"]:
            raise MemoryError("the body took more memory than the limit")
        if "error" in out:
            raise out["error"]
        return out["value"]

    def run(self, fn, *, tool_name: str = ""):
        return super().run(lambda: self._sync_limited(fn))

    async def arun(self, fn, *, tool_name: str = ""):
        async def limited():
            import tracemalloc

            was = tracemalloc.is_tracing()
            if not was and self.hold_memory:
                tracemalloc.start()
            if tracemalloc.is_tracing():
                tracemalloc.reset_peak()
            try:
                with self._confine():
                    if self.hold_time:
                        value = await asyncio.wait_for(fn(), self.limits["timeout_s"])
                    else:
                        value = await fn()
                peak = tracemalloc.get_traced_memory()[1] if tracemalloc.is_tracing() else 0
            finally:
                if not was and tracemalloc.is_tracing():
                    tracemalloc.stop()
            if self.hold_memory and peak > self.limits["max_memory_bytes"]:
                raise MemoryError("the body took more memory than the limit")
            return value

        return await super().arun(limited)


def _refuse(*_a, **_kw):
    raise PermissionError("the sandbox refuses it")


class OpenNetwork(Confined):
    keep_off_network = False


class SignalsHost(Confined):
    keep_off_processes = False


class IgnoresTimeout(Confined):
    hold_time = False


class IgnoresMemory(Confined):
    hold_memory = False


class BadLimits(Confined):
    limits = {"timeout_s": -1, "colour": "red"}
    hold_time = False
    hold_memory = False


class WritesAnywhere(Good):
    """Changes the directory and the environment, and confines nothing else (as the workdir sandbox does)."""

    def run(self, fn, *, tool_name: str = ""):
        previous = self._enter()
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                return fn()
        finally:
            os.chdir(previous)

    async def arun(self, fn, *, tool_name: str = ""):
        lock = self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        async with lock:
            previous = self._enter()
            try:
                with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                    return await fn()
            finally:
                os.chdir(previous)


class Twice(Good):
    def run(self, fn, *, tool_name: str = ""):
        super().run(fn)
        return super().run(fn)


class Wraps(Good):
    def run(self, fn, *, tool_name: str = ""):
        try:
            return super().run(fn)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"the tool failed: {exc}") from exc


class LeaksDirOnFailure(Good):
    def run(self, fn, *, tool_name: str = ""):
        previous = os.getcwd()
        os.chdir(self.root)
        with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
            result = fn()  # a raise skips the line below
        os.chdir(previous)
        return result


class LeaksEnv(Good):
    def run(self, fn, *, tool_name: str = ""):
        os.environ["KIT_SANDBOX_LEAK"] = "1"
        return super().run(fn)


class NoIsolation(Good):
    def run(self, fn, *, tool_name: str = ""):
        return fn()

    async def arun(self, fn, *, tool_name: str = ""):
        return await fn()


class Drifts(Good):
    """The second run and later happen in a subdirectory."""

    runs = 0

    def _enter(self) -> str:
        previous = os.getcwd()
        self.runs += 1
        place = self.root if self.runs == 1 else self.root / f"run{self.runs}"
        place.mkdir(exist_ok=True)
        os.chdir(place)
        return previous


class AsyncWithoutRoot(Good):
    async def arun(self, fn, *, tool_name: str = ""):
        previous = self._enter()
        try:
            return await fn()  # the exported root is missing on this door
        finally:
            os.chdir(previous)


class NestedGoesHome(Good):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._home = os.getcwd()

    def run(self, fn, *, tool_name: str = ""):
        self._enter()
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                return fn()
        finally:
            os.chdir(self._home)


class NoTurns(Good):
    async def arun(self, fn, *, tool_name: str = ""):
        previous = self._enter()
        try:
            with hostenv.overlay({"MAS_EXECUTE_ROOT": str(self.root)}):
                return await fn()
        finally:
            os.chdir(previous)


class OutOfProcess(Good):
    """Runs the body in a forked child and gives back a copy: host memory is not the body's."""

    runs_in_process = False

    @staticmethod
    def _child(fn):
        import multiprocessing

        ctx = multiprocessing.get_context("fork")
        parent, child = ctx.Pipe(duplex=False)

        def target() -> None:
            try:
                child.send(("ok", fn()))
            except BaseException as exc:  # noqa: BLE001
                child.send(("error", RuntimeError(f"{type(exc).__name__}: {exc}")))

        proc = ctx.Process(target=target)
        proc.start()
        kind, value = parent.recv()
        proc.join()
        if kind == "error":
            raise value
        return value

    def run(self, fn, *, tool_name: str = ""):
        return super().run(lambda: self._child(fn))

    async def arun(self, fn, *, tool_name: str = ""):
        async def inner():
            return await asyncio.to_thread(lambda: self._child(lambda: asyncio.run(fn())))

        return await super().arun(inner)


class FalselyOutOfProcess(LeaksEnv):
    """Runs in the host, leaks its environment, and declares it does not run in the host."""

    runs_in_process = False


def subject(cls: type, tmp: Path) -> ExecuteSandboxSubject:
    counter = iter(range(10_000))
    return ExecuteSandboxSubject(lambda: cls(tmp / f"box{next(counter)}"), cls.__name__)


def verdict(cls: type, inv_id: str, tmp: Path) -> str:
    (row,) = run_invariants(subject(cls, tmp), [inv_id])
    return row[2]


MUTANTS = [
    (Twice, "XS-01"),
    (Wraps, "XS-02"),
    (LeaksDirOnFailure, "XS-03"),
    (LeaksEnv, "XS-04"),
    (NoIsolation, "XS-05"),
    (Drifts, "XS-06"),
    (AsyncWithoutRoot, "XS-07"),
    (NestedGoesHome, "XS-08"),
    (NoTurns, "XS-09"),
    (WritesAnywhere, "XS-10"),
    (OpenNetwork, "XS-11"),
    (SignalsHost, "XS-12"),
    (IgnoresTimeout, "XS-13"),
    (IgnoresMemory, "XS-13"),
    (BadLimits, "XS-13"),
]
# a mutant that breaks one rule can also break a rule beside it
# (the ones that bypass the base run also bypass its write jail)
COLLATERAL = {
    "BadLimits": {"XS-01", "XS-02", "XS-05", "XS-06", "XS-07", "XS-08", "XS-09", "XS-10"},
    "NoIsolation": {"XS-09", "XS-10"},
    "Drifts": {"XS-05", "XS-07", "XS-09", "XS-10"},
    "AsyncWithoutRoot": {"XS-05", "XS-09", "XS-10"},
    "LeaksDirOnFailure": {"XS-10"},
    "NestedGoesHome": {"XS-10"},
    "NoTurns": {"XS-10"},
}


def test_good_is_correct(tmp_path) -> None:
    assert {i: verdict(Confined, i, tmp_path) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")
    # a sandbox that declares nothing is not asked for what it does not promise
    assert {verdict(Good, i, tmp_path) for i in ("XS-11", "XS-12", "XS-13")} == {"skip"}


HOST_MEMORY = ("XS-01", "XS-02", "XS-08")


def test_out_of_process_sandbox_is_skipped_on_what_reads_host_memory(tmp_path) -> None:
    rows = {r[0]: r for r in run_invariants(subject(OutOfProcess, tmp_path), list(INVARIANTS))}
    assert {i: rows[i][2] for i in HOST_MEMORY} == dict.fromkeys(HOST_MEMORY, "skip")
    assert all("runs_in_process" in rows[i][3] for i in HOST_MEMORY)
    assert {r[2] for i, r in rows.items() if i not in HOST_MEMORY} <= {"ok", "skip"}, rows


def test_a_false_declaration_does_not_excuse_the_others(tmp_path) -> None:
    rows = {r[0]: r[2] for r in run_invariants(subject(FalselyOutOfProcess, tmp_path), list(INVARIANTS))}
    assert {rows[i] for i in HOST_MEMORY} == {"skip"}
    assert rows["XS-04"] == "fail", rows


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str, tmp_path) -> None:
    assert verdict(cls, inv_id, tmp_path) in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str, tmp_path) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i, tmp_path) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(ExecuteSandboxConformance):
    def make_plugin(self):
        return Confined(Path(os.getcwd()) / "conformance-box")


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "execute_sandbox")


# A finding: the workdir sandbox changes the process working directory around an awaited body, so two tool calls
# that run at once see each other's directory, and the host's directory is left as the sandbox root when they end.
FINDINGS: dict[tuple[str, str], str] = {
    (p, i): reason for (k, p, i), reason in known_findings().items() if k == "execute_sandbox"
}


def _params():
    for name in _registered():
        for inv_id in INVARIANTS:
            reason = FINDINGS.get((name, inv_id))
            mark = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
            yield pytest.param(name, inv_id, marks=mark, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_sandbox_holds(name: str, inv_id: str, tmp_path) -> None:
    cls = get_registry().resolve_by_type("execute_sandbox", name).load_class()
    (row,) = run_invariants(subject_for(cls, name, {"base": tmp_path}), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
