#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""An execute sandbox that declares every confinement the contract asks about, so their invariants run on a plugin."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import weakref
from pathlib import Path
from unittest import mock

from mas.runtime import hostenv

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


class _Base:
    """The workdir idea, with calls that run at once taking turns, and a body that may write only in the place."""

    name = "reference"
    confines_writes = True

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


class _Confined(_Base):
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


class Jail(_Confined):
    """A sandbox that declares every confinement the contract asks about, in process and on every platform: writes
    only in its place, no network, no signals to other processes, a time and a memory limit, and no read under a
    ``vault`` directory. It confines by guarding the calls a body makes, which is enough for the kit to probe the
    invariants; the kernel-level sandbox is the ``confined`` plugin (see ``Sandbox`` below)."""

    reference_note = "portable in-process jail (no OS confinement backend ran)"
    confines_reads = True
    keep_out_of_vault = True
    vault: Path | None = None

    def __init__(self, root, *a, **kw):
        super().__init__(root, *a, **kw)
        type(self).vault = Path(root).parent / "vault"
        self.vault.mkdir(exist_ok=True)
        (self.vault / "key.txt").write_text("secret", encoding="utf-8")
        self.denied_reads = (str(self.vault),)

    def _confine(self):
        stack = super()._confine()
        if self.keep_out_of_vault:
            real_open, real_listdir = open, os.listdir
            vault = Path(os.path.realpath(self.vault))

            def under(path) -> bool:
                try:
                    target = Path(os.path.realpath(os.fsdecode(path)))
                except (TypeError, ValueError):
                    return False
                return target == vault or vault in target.parents

            def guarded_open(file, *a, **kw):
                if under(file):
                    raise PermissionError("the sandbox does not let a body read there")
                return real_open(file, *a, **kw)

            def guarded_listdir(path="."):
                if under(path):
                    raise PermissionError("the sandbox does not let a body read there")
                return real_listdir(path)

            stack.enter_context(mock.patch("builtins.open", guarded_open))
            stack.enter_context(mock.patch.object(os, "listdir", guarded_listdir))
        return stack


def _refuse(*_a, **_kw):
    raise PermissionError("the sandbox refuses it")


_ARGS = {"timeout_s": 1.0, "deny_network": True, "deny_signals": True}
_chosen: list[type] = []


def _os_confined() -> type | None:
    """The OS-backed ``confined`` sandbox with every confinement on, when this machine has a backend that does all of
    them (Seatbelt; Landlock of a new enough kernel): a class made over a vault the body may not read. ``None`` when it
    refuses to exist here (no backend, or an option the kernel cannot enforce): it never runs unconfined."""
    import atexit
    import shutil
    import tempfile

    from mas.library.standard.plugins.sandbox.confined import ConfinedSandbox

    vault = Path(os.path.realpath(tempfile.mkdtemp(prefix="mas-kit-vault-")))
    atexit.register(shutil.rmtree, vault, ignore_errors=True)
    (vault / "key.txt").write_text("secret", encoding="utf-8")

    class OsConfined(ConfinedSandbox):
        """``confined`` with the network, signals and reads of a vault refused and a time limit of one second."""

        reference_note = f"OS-backed confined sandbox ({'seatbelt' if sys.platform == 'darwin' else 'landlock'})"

        def __init__(self, root, **kw):
            super().__init__(root, **{**_ARGS, "deny_read": [str(vault)], **kw})

    verdict = _probe()
    if verdict == "unavailable":
        return None
    if verdict == "loopback":
        # on some machines a process that has run a confined body cannot reach its own loopback afterwards: the network
        # check (XS-11) would then fail on the machine, not on the sandbox, so the portable jail stands in
        Jail.reference_note = "portable in-process jail (the OS backend leaves the host's loopback unreachable here)"
        return None
    return OsConfined


_PROBE = """
import socket, sys, tempfile
from pathlib import Path
from mas.library.standard.plugins.sandbox.confined import ConfinedSandbox, SandboxUnavailable
try:
    box = ConfinedSandbox(Path(tempfile.mkdtemp()) / "box", timeout_s=1.0, deny_network=True, deny_signals=True)
    box.run(lambda: 1)
except (SandboxUnavailable, OSError, RuntimeError):
    sys.exit(2)
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(8)
for _ in range(3):
    box.run(lambda: None)
    try:
        socket.create_connection(("127.0.0.1", server.getsockname()[1]), timeout=1).close()
    except OSError:
        sys.exit(1)
"""


def _probe() -> str:
    """Ask a process of its own whether the OS-backed sandbox exists here and leaves its host able to reach a server of
    its own on loopback: ``ok``, ``unavailable`` or ``loopback``. A process of its own, so that this one never runs a
    confined body while it chooses."""
    import subprocess

    try:
        code = subprocess.run([sys.executable, "-c", _PROBE], timeout=60, capture_output=True).returncode
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return {0: "ok", 1: "loopback"}.get(code, "unavailable")


def __getattr__(name: str) -> type:
    """``Sandbox`` is the OS-backed ``confined`` sandbox where the machine has a backend for every confinement, and the
    portable :class:`Jail` where it has not; ``reference_note`` on the class says which one this is."""
    if name != "Sandbox":
        raise AttributeError(name)
    if not _chosen:
        _chosen.append(_os_confined() or Jail)
    return _chosen[0]


def which() -> str:
    """The name of the reference sandbox that runs here, for a report."""
    return str(getattr(__getattr__("Sandbox"), "reference_note", "?"))
