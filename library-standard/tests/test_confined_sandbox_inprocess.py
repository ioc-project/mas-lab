#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The ``confined`` sandbox without an OS backend: the child, the parent and each backend, with the kernel replaced.

The real confinement is tested in ``test_confined_sandbox.py`` where the OS gives one. These tests run everywhere and
drive each part in this process, so the code that runs in a forked child is measured too."""

from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.plugins.sandbox import confined
from mas.library.standard.plugins.sandbox.confined import ConfinedSandbox, SandboxUnavailable
from mas.runtime import hostenv


class _Exit(BaseException):
    """Stands for ``os._exit`` in the child."""


def _sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, applied: list[Path] | None = None, **kw: Any):
    monkeypatch.setattr(confined, "_backend", lambda: ("fake", (applied if applied is not None else []).append))
    return ConfinedSandbox(tmp_path / "root", **kw)


def _child(sb: ConfinedSandbox, fn: Any, is_async: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Run the child side in this process: what it exits with and what it sent back."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    monkeypatch.setattr(confined, "_IN_CHILD", False)

    def leave(code: int) -> None:
        raise _Exit(code)

    monkeypatch.setattr(os, "_exit", leave)
    rfd, wfd = os.pipe()
    code = None
    try:
        sb._child(wfd, fn, is_async)
    except _Exit as done:
        code = done.args[0]
    data = os.read(rfd, 1 << 20)
    os.close(rfd)
    if not data:
        return code, None
    try:
        return code, ("ok", confined._decode(data))
    except BaseException as exc:  # noqa: BLE001  (the parent side raises what the child sent)
        return code, ("err", exc)


def test_the_child_confines_itself_then_runs_the_body_in_the_root(tmp_path: Path, monkeypatch) -> None:
    # kills: a body run before the restriction, or outside root, or without the environment it is told about
    applied: list[Path] = []
    sb = _sandbox(tmp_path, monkeypatch, applied)
    seen = lambda: (os.getcwd(), hostenv.get("MAS_EXECUTE_ROOT"), tempfile.gettempdir(), confined._IN_CHILD)  # noqa: E731
    code, (kind, value) = _child(sb, seen, False, monkeypatch, tmp_path)
    real_root = os.path.realpath(tmp_path / "root")
    assert (code, kind) == (0, "ok")
    assert value == [real_root, str(tmp_path / "root"), os.path.join(real_root, ".tmp"), True]
    assert applied == [Path(real_root)]


def test_the_child_sends_back_what_the_body_raised(tmp_path: Path, monkeypatch) -> None:
    # kills: a failing body reported as success, or its error lost
    sb = _sandbox(tmp_path, monkeypatch)

    def body() -> None:
        raise ValueError("boom", 7)

    code, (kind, error) = _child(sb, body, False, monkeypatch, tmp_path)
    assert (code, kind) == (0, "err")
    assert isinstance(error, ValueError) and error.args == ("boom", 7)


def test_a_result_json_cannot_encode_comes_back_as_its_repr(tmp_path: Path, monkeypatch) -> None:
    # kills: an unencodable result ending the child with nothing sent; a tuple that stays a tuple (JSON rule: list)
    sb = _sandbox(tmp_path, monkeypatch)
    code, (kind, value) = _child(sb, lambda: {"t": (1, 2), "f": len}, False, monkeypatch, tmp_path)
    assert (code, kind) == (0, "ok") and value == {"t": [1, 2], "f": repr(len)}
    code, (kind, value) = _child(sb, lambda: {(1, 2): 3}, False, monkeypatch, tmp_path)
    assert kind == "ok" and value == "{(1, 2): 3}"


_RAN: list[str] = []


def _boom(cmd: str) -> None:
    _RAN.append(cmd)  # stands for os.system


class _Evil:
    def __reduce__(self) -> Any:
        return (_boom, ("pwned",))


def test_the_parent_never_unpickles_what_the_child_sends(tmp_path: Path, monkeypatch) -> None:
    # kills: pickle.loads on child bytes: a body that returns an object with __reduce__ ran code in the parent
    import pickle

    ran = _RAN
    ran.clear()
    with pytest.raises(RuntimeError, match="unreadable result"):
        confined._decode(pickle.dumps(("ok", _Evil())))  # what a body that writes the pipe itself could send
    assert ran == []
    sb = _sandbox(tmp_path, monkeypatch)
    code, (kind, value) = _child(sb, _Evil, False, monkeypatch, tmp_path)  # the class, called by the child's own fn()
    assert kind == "ok" and isinstance(value, str) and ran == []
    code, (kind, value) = _child(sb, lambda: _Evil(), False, monkeypatch, tmp_path)
    assert kind == "ok" and "_Evil" in value and ran == []


def test_only_builtin_exception_types_are_rebuilt_in_the_parent(tmp_path: Path, monkeypatch) -> None:
    # kills: an exception type chosen by the body: only the allowlist comes back as itself
    class Custom(Exception):
        pass

    sb = _sandbox(tmp_path, monkeypatch)

    def body() -> None:
        raise Custom("mine")

    code, (kind, error) = _child(sb, body, False, monkeypatch, tmp_path)
    assert kind == "err" and type(error) is RuntimeError and "Custom" in str(error) and "mine" in str(error)
    assert isinstance(confined._rebuild("PermissionError", "x", [13, "denied"]), PermissionError)
    assert type(confined._rebuild("os.system", "x", [])) is RuntimeError  # not a name in builtins
    with pytest.raises(RuntimeError, match="unreadable"):
        confined._decode(b'{"err": ["ValueError", 1, []]}')


def test_the_child_runs_an_async_body_on_a_loop_of_its_own(tmp_path: Path, monkeypatch) -> None:
    # kills: an async body that never runs, or runs on the host's loop
    sb = _sandbox(tmp_path, monkeypatch)

    async def body() -> str:
        await asyncio.sleep(0)
        return "async done"

    code, (kind, value) = _child(sb, body, True, monkeypatch, tmp_path)
    assert (code, kind, value) == (0, "ok", "async done")


def test_a_backend_that_cannot_apply_stops_the_body_in_the_child(tmp_path: Path, monkeypatch) -> None:
    # kills: a body that runs although the restriction was refused
    sb = _sandbox(tmp_path, monkeypatch)
    ran: list[int] = []

    def refuse(root: Path) -> None:
        raise SandboxUnavailable("refused")

    sb._apply = refuse
    code, (kind, error) = _child(sb, lambda: ran.append(1), False, monkeypatch, tmp_path)
    assert (code, kind) == (0, "err") and isinstance(error, SandboxUnavailable) and ran == []


def test_the_child_sets_the_memory_limit_before_the_body(tmp_path: Path, monkeypatch) -> None:
    # kills: a memory cap that is accepted and never applied
    import resource

    monkeypatch.setattr(sys, "platform", "linux")
    sb = _sandbox(tmp_path, monkeypatch, max_memory_bytes=1 << 30)
    limits: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(resource, "setrlimit", lambda which, pair: limits.append((which, pair)))
    code, (kind, _value) = _child(sb, lambda: 1, False, monkeypatch, tmp_path)
    assert (code, kind) == (0, "ok") and limits == [(resource.RLIMIT_AS, (1 << 30, 1 << 30))]


def test_a_body_that_runs_inside_a_confined_child_runs_straight(tmp_path: Path, monkeypatch) -> None:
    # kills: a nested sandbox call forking again from inside the restriction
    sb = _sandbox(tmp_path, monkeypatch)
    monkeypatch.setattr(confined, "_IN_CHILD", True)

    async def inner() -> int:
        return 2

    assert sb.run(lambda: 1) == 1
    assert asyncio.run(sb.arun(inner)) == 2


def _forked(exit_with: int | None, kill: bool = False) -> tuple[int, int]:
    rfd, wfd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(rfd)
        if kill:
            os.kill(os.getpid(), signal.SIGKILL)
        os._exit(exit_with or 0)
    os.close(wfd)
    return pid, rfd


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_child_that_ends_without_a_result_is_an_error_that_says_how(tmp_path: Path, monkeypatch) -> None:
    # kills: a dead child read as an empty success
    sb = _sandbox(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match=r"without a result \(exit 3\)"):
        sb._collect(*_forked(3))
    with pytest.raises(RuntimeError, match=r"without a result \(signal"):
        sb._collect(*_forked(None, kill=True))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_result_is_read_when_the_pipe_has_a_descriptor_above_1023(tmp_path: Path, monkeypatch) -> None:
    # kills: select() on the result pipe, which refuses a descriptor above 1023 in a process with many open files
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = 1100
    if hard != resource.RLIM_INFINITY and hard < wanted + 8:
        pytest.skip("the descriptor limit cannot be raised above 1100")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, wanted + 8), hard))
    sb = _sandbox(tmp_path, monkeypatch)
    pid, rfd = _forked(3)
    high = os.dup2(rfd, wanted)
    os.close(rfd)
    try:
        with pytest.raises(RuntimeError, match=r"without a result \(exit 3\)"):
            sb._collect(pid, high)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_the_forked_process_closes_the_read_end_and_hands_the_write_end_to_the_child_side(
    tmp_path: Path, monkeypatch
) -> None:
    # kills: a child that keeps the read end open, so the parent never sees the end of the pipe
    sb = _sandbox(tmp_path, monkeypatch)
    handed: list[int] = []

    def child_side(wfd: int, fn: Any, is_async: bool) -> None:
        handed.append(wfd)
        os.close(wfd)
        raise _Exit(0)

    monkeypatch.setattr(os, "fork", lambda: 0)
    monkeypatch.setattr(sb, "_child", child_side)
    with pytest.raises(_Exit):
        sb._spawn(lambda: None, False)
    assert len(handed) == 1


def test_options_that_make_no_sense_are_refused(tmp_path: Path, monkeypatch) -> None:
    # kills: a zero, negative or boolean limit accepted, and a memory cap promised where it is not enforced
    for bad in (0, -1, True, "1"):
        with pytest.raises(ValueError, match="timeout_s"):
            _sandbox(tmp_path, monkeypatch, timeout_s=bad)
    for bad in (0, -5, True, 1.5):
        with pytest.raises(ValueError, match="max_memory_bytes"):
            _sandbox(tmp_path, monkeypatch, max_memory_bytes=bad)
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(SandboxUnavailable, match="only enforced on Linux"):
        _sandbox(tmp_path, monkeypatch, max_memory_bytes=1 << 20)


# ---- the backends, with the system calls replaced ----------------------------------------------------------------


def test_seatbelt_is_given_a_profile_that_denies_writes_except_under_the_root(monkeypatch) -> None:
    # kills: a profile that allows writes elsewhere, or a root with a quote that breaks out of the profile
    profiles: list[str] = []

    def init(profile: bytes, flags: int, errp: Any) -> int:
        profiles.append(profile.decode())
        return 0

    init.argtypes = None  # type: ignore[attr-defined]
    monkeypatch.setattr(ctypes, "CDLL", lambda name: types.SimpleNamespace(sandbox_init=init))
    confined._seatbelt_apply(Path('/r/a"b'))
    assert "(deny file-write*)" in profiles[0] and '(subpath "/r/a\\"b")' in profiles[0]


def test_seatbelt_refusal_is_reported_with_the_system_message(monkeypatch) -> None:
    # kills: a refused profile treated as applied
    def init(profile: bytes, flags: int, errp: Any) -> int:
        errp._obj.value = b"bad profile"
        return 1

    monkeypatch.setattr(ctypes, "CDLL", lambda name: types.SimpleNamespace(sandbox_init=init))
    with pytest.raises(SandboxUnavailable, match="bad profile"):
        confined._seatbelt_apply(Path("/r"))


class _Libc:
    """The system calls Landlock makes, scripted: ``fail`` names the one that returns an error."""

    def __init__(self, abi: int = 3, fail: str = "") -> None:
        self.abi, self.fail = abi, fail
        self.calls: list[tuple[Any, ...]] = []
        self.fd = os.open(os.devnull, os.O_RDONLY)

    def syscall(self, number: int, *args: Any) -> int:
        self.calls.append((number, *args))
        if number == confined._LL_CREATE:
            if args[0] is None:
                return self.abi
            return -1 if self.fail == "create" else self.fd
        if number == confined._LL_ADD:
            return -1 if self.fail == "add" else 0
        return -1 if self.fail == "restrict" else 0

    def prctl(self, *args: Any) -> int:
        self.calls.append(("prctl", *args))
        return -1 if self.fail == "prctl" else 0


def _landlock(monkeypatch: pytest.MonkeyPatch, libc: _Libc, abi: int | None = None) -> None:
    monkeypatch.setattr(os, "O_PATH", 0, raising=False)
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: libc)
    monkeypatch.setattr(confined, "_landlock_abi", lambda: libc.abi if abi is None else abi)


@pytest.mark.parametrize(
    ("abi", "extra"),
    [(1, 0), (2, confined._LL_REFER), (3, confined._LL_REFER | confined._LL_TRUNCATE)],
)
def test_landlock_handles_more_access_kinds_on_a_newer_kernel(
    monkeypatch, abi: int, extra: int, tmp_path: Path
) -> None:
    # kills: write rights left out on a kernel that knows them, or asked for on one that does not
    libc = _Libc(abi)
    _landlock(monkeypatch, libc)
    confined._landlock_apply(tmp_path)
    create = next(c for c in libc.calls if c[0] == confined._LL_CREATE and c[1] is not None)
    assert list(create[1]._obj) == [confined._LL_WRITE_BITS | extra] + [0] * (len(create[1]._obj) - 1)
    assert create[2] == 8 * len(create[1]._obj)  # an older kernel is given only the fields it knows
    adds = [c for c in libc.calls if c[0] == confined._LL_ADD]
    assert len(adds) == 2 and adds[0][3]._obj.allowed_access == confined._LL_WRITE_BITS | extra
    assert adds[1][3]._obj.allowed_access == (1 << 1) | (confined._LL_TRUNCATE if abi >= 3 else 0)
    assert ("prctl", 38, 1, 0, 0, 0) in libc.calls
    with pytest.raises(OSError):
        os.fstat(libc.fd)  # the ruleset fd is closed once the restriction holds


@pytest.mark.parametrize(
    ("abi", "net", "signals", "fields"),
    [
        (4, True, False, [confined._LL_NET_BIND_CONNECT]),
        (6, True, True, [confined._LL_NET_BIND_CONNECT, confined._LL_SCOPE_SIGNAL]),
        (6, False, True, [0, confined._LL_SCOPE_SIGNAL]),
        (6, False, False, [0, 0]),
    ],
)
def test_landlock_asks_for_the_network_and_signal_scopes_the_kernel_knows(
    monkeypatch, abi: int, net: bool, signals: bool, fields: list[int], tmp_path: Path
) -> None:
    # kills: a network or signal restriction asked for but not put in the ruleset
    libc = _Libc(abi)
    _landlock(monkeypatch, libc)
    confined._landlock_apply(tmp_path, deny_network=net, deny_signals=signals)
    create = next(c for c in libc.calls if c[0] == confined._LL_CREATE and c[1] is not None)
    assert list(create[1]._obj)[1:] == fields


@pytest.mark.parametrize(
    ("abi", "net", "signals", "message"),
    [(3, True, False, "deny_network needs Landlock ABI 4"), (5, False, True, "deny_signals needs Landlock ABI 6")],
)
def test_landlock_refuses_a_restriction_the_kernel_cannot_apply(
    monkeypatch, abi: int, net: bool, signals: bool, message: str, tmp_path: Path
) -> None:
    # kills: a promised network or signal confinement silently dropped on an old kernel
    libc = _Libc(abi)
    _landlock(monkeypatch, libc)
    with pytest.raises(SandboxUnavailable, match=message):
        confined._landlock_apply(tmp_path, deny_network=net, deny_signals=signals)
    assert not [c for c in libc.calls if c[0] == confined._LL_CREATE and c[1] is not None]
    os.close(libc.fd)


def test_the_options_that_deny_the_network_and_signals_reach_the_backend_and_are_declared(
    tmp_path: Path, monkeypatch
) -> None:
    # kills: deny_network / deny_signals accepted but not passed to the backend or not declared on the instance
    seen: list[dict[str, bool]] = []
    monkeypatch.setattr(confined, "_backend", lambda: ("fake", lambda root, **kw: seen.append(kw)))
    plain = ConfinedSandbox(tmp_path / "a")
    assert not plain.confines_network and not plain.confines_processes
    both = ConfinedSandbox(tmp_path / "b", deny_network=True, deny_signals=True)
    assert both.confines_network and both.confines_processes
    both._apply(tmp_path)
    assert seen == [{"deny_network": True, "deny_signals": True}]
    net = ConfinedSandbox(tmp_path / "c", deny_network=True)
    assert net.confines_network and not net.confines_processes


@pytest.mark.parametrize(
    ("fail", "message"),
    [
        ("create", "landlock_create_ruleset failed"),
        ("add", "landlock_add_rule failed"),
        ("prctl", "no_new_privs"),
        ("restrict", "landlock_restrict_self failed"),
    ],
)
def test_landlock_refuses_when_any_step_fails(monkeypatch, fail: str, message: str, tmp_path: Path) -> None:
    # kills: a half-applied restriction treated as confinement
    libc = _Libc(3, fail)
    _landlock(monkeypatch, libc)
    with pytest.raises(SandboxUnavailable, match=message):
        confined._landlock_apply(tmp_path)
    if fail != "create":
        with pytest.raises(OSError):
            os.fstat(libc.fd)  # kills: a ruleset handle left open when a later step fails


def test_landlock_is_refused_on_a_kernel_without_it(monkeypatch, tmp_path: Path) -> None:
    # kills: confinement claimed on a kernel that has no Landlock
    _landlock(monkeypatch, _Libc(0), abi=0)
    with pytest.raises(SandboxUnavailable, match="not available in this kernel"):
        confined._landlock_apply(tmp_path)


def test_the_landlock_abi_is_zero_off_linux_and_when_the_call_cannot_be_made(monkeypatch) -> None:
    # kills: an abi guessed on a machine that cannot say
    monkeypatch.setattr(sys, "platform", "darwin")
    assert confined._landlock_abi() == 0
    monkeypatch.setattr(sys, "platform", "linux")

    def no_libc(*a: Any, **k: Any) -> Any:
        raise OSError("no libc")

    monkeypatch.setattr(ctypes, "CDLL", no_libc)
    assert confined._landlock_abi() == 0
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: types.SimpleNamespace())  # no ``syscall``
    assert confined._landlock_abi() == 0
    libc = _Libc(4)
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: libc)
    assert confined._landlock_abi() == 4 and libc.calls == [(confined._LL_CREATE, None, 0, 1)]
    os.close(libc.fd)


def test_the_backend_is_chosen_from_the_system(monkeypatch) -> None:
    # kills: the wrong backend on a system, or one claimed where its library is missing
    monkeypatch.setattr(confined.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda name: types.SimpleNamespace(sandbox_init=object()))
    assert confined._backend() == ("seatbelt", confined._seatbelt_apply)

    def missing(name: str) -> Any:
        raise OSError(name)

    monkeypatch.setattr(ctypes, "CDLL", missing)
    assert confined._backend() is None
    monkeypatch.setattr(ctypes, "CDLL", lambda name: types.SimpleNamespace())  # no ``sandbox_init``
    assert confined._backend() is None
    monkeypatch.setattr(confined.platform, "system", lambda: "Linux")
    monkeypatch.setattr(confined, "_landlock_abi", lambda: 3)
    assert confined._backend() == ("landlock", confined._landlock_apply)
    monkeypatch.setattr(confined, "_landlock_abi", lambda: 0)
    assert confined._backend() is None


# -- deny_read ------------------------------------------------------------------------------------------------------


def test_the_places_landlock_may_read_leave_out_only_the_denied_path(tmp_path: Path) -> None:
    # kills: a denied path granted, a sibling forgotten, a symlink followed, or the walk stopping at the first level
    (tmp_path / "keep" / "deep").mkdir(parents=True)
    (tmp_path / "keep" / "deep" / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "secret" / "inner").mkdir(parents=True)
    (tmp_path / "top.txt").write_text("t", encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "secret")
    denied = tmp_path / "keep" / "deep"
    places = confined._readable_places((str(denied),))
    real = Path(os.path.realpath(tmp_path))
    assert real / "secret" in places and real / "top.txt" in places  # siblings above the denied path
    assert real / "keep" not in places and denied.resolve() not in places  # opened, not granted whole
    assert not any(p == real / "link" for p in places)  # a symlink is the kernel's business
    assert all(denied.resolve() not in (p, *p.parents) or p == denied.resolve().parent for p in places)
    assert Path("/") not in places and not any(p == denied.resolve() for p in places)


def test_the_walk_skips_an_unlistable_directory(tmp_path: Path, monkeypatch) -> None:
    # kills: an OSError while listing a directory crashing the child before the body runs
    real_scandir = os.scandir

    def scandir(path):
        if str(path).endswith("bad"):
            raise PermissionError(path)
        return real_scandir(path)

    (tmp_path / "bad" / "x").mkdir(parents=True)
    monkeypatch.setattr(os, "scandir", scandir)
    places = confined._readable_places((str(tmp_path / "bad" / "x"),))
    assert Path(os.path.realpath(tmp_path)) / "bad" not in places


def test_landlock_handles_reads_and_grants_them_elsewhere_when_a_path_is_denied(monkeypatch, tmp_path: Path) -> None:
    # kills: deny_read accepted but the read rights not handled, or no grant for the rest of the file system
    libc = _Libc(3)
    _landlock(monkeypatch, libc)
    (tmp_path / "root").mkdir()
    (tmp_path / "hide").mkdir()
    monkeypatch.setattr(confined, "_readable_places", lambda denied: [tmp_path / "root", tmp_path])
    confined._landlock_apply(tmp_path / "root", deny_read=(str(tmp_path / "hide"),))
    create = next(c for c in libc.calls if c[0] == confined._LL_CREATE and c[1] is not None)
    reads = confined._LL_READ_FILE | confined._LL_READ_DIR
    assert list(create[1]._obj)[0] & reads == reads
    adds = [c[3]._obj.allowed_access for c in libc.calls if c[0] == confined._LL_ADD]
    assert adds[0] & reads == reads and reads in adds[2:]


def test_without_deny_read_landlock_does_not_handle_reads(monkeypatch, tmp_path: Path) -> None:
    # kills: reads handled by default, which would lock the body out of the whole disk
    libc = _Libc(3)
    _landlock(monkeypatch, libc)
    confined._landlock_apply(tmp_path)
    create = next(c for c in libc.calls if c[0] == confined._LL_CREATE and c[1] is not None)
    assert list(create[1]._obj)[0] & (confined._LL_READ_FILE | confined._LL_READ_DIR) == 0


def test_a_place_that_cannot_be_opened_stays_unreadable(monkeypatch, tmp_path: Path) -> None:
    # kills: one place that vanished between the walk and the rule making the sandbox fail to exist
    libc = _Libc(3)
    _landlock(monkeypatch, libc)
    (tmp_path / "root").mkdir()
    monkeypatch.setattr(confined, "_readable_places", lambda denied: [tmp_path / "gone"])
    monkeypatch.setattr(os, "O_PATH", os.O_RDONLY, raising=False)
    confined._landlock_apply(tmp_path / "root", deny_read=("/nowhere",))
    assert len([c for c in libc.calls if c[0] == confined._LL_ADD]) == 2  # root and /dev/null only


def test_deny_read_reaches_the_backend_and_is_declared(tmp_path: Path, monkeypatch) -> None:
    # kills: deny_read accepted but not passed on, not made absolute, or not declared
    seen: list[dict] = []
    monkeypatch.setattr(confined, "_backend", lambda: ("fake", lambda root, **kw: seen.append(kw)))
    assert ConfinedSandbox(tmp_path / "a").confines_reads is False
    box = ConfinedSandbox(tmp_path / "b", deny_read=["~/x", "rel"])
    assert box.confines_reads is True
    box._apply(tmp_path)
    assert seen == [{"deny_read": (os.path.expanduser("~/x"), os.path.abspath("rel"))}]
    for bad in ("one-string", [""], [3]):
        with pytest.raises(ValueError, match="deny_read"):
            ConfinedSandbox(tmp_path / "c", deny_read=bad)
