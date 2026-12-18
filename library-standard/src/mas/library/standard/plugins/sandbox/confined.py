#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Confined execute-sandbox plugin: the body runs in a child process that the OS stops from writing outside ``root``."""

from __future__ import annotations

import asyncio
import builtins
import contextvars
import ctypes
import json
import os
import platform
import selectors
import signal
import sys
import tempfile
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from mas.runtime import hostenv
from mas.runtime.aio import new_thread

T = TypeVar("T")

_ROOT_KEY = "MAS_EXECUTE_ROOT"
_IN_CHILD = False  # True in a confined child: a nested call is already confined and runs straight


class SandboxUnavailable(RuntimeError):
    """No confinement backend on this machine: the sandbox refuses to exist rather than run unconfined."""


class SandboxTimeout(TimeoutError):
    """The body ran longer than ``timeout_s`` and its process was killed."""


# ---------------------------------------------------------------------------------------------------------------
# Backends. A body cannot be confined from inside the process that holds the host's state, so each call runs in a
# forked child that puts the restriction on itself before it runs the body. Each backend is a function applied in
# the child: it raises if it cannot confine, and the body then never runs.


def _quote(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _seatbelt_apply(
    root: Path, *, deny_network: bool = False, deny_signals: bool = False, deny_read: tuple[str, ...] = ()
) -> None:
    """macOS: the Seatbelt kernel sandbox (what ``sandbox-exec`` drives), applied to this process with the same profile
    language. Reads stay open; writes are refused except under ``root`` and a few device nodes. ``deny_network`` also
    refuses every network operation; ``deny_signals`` refuses a signal to any process but the body itself;
    ``deny_read`` refuses reading anything under the listed paths (``root`` stays readable)."""
    path = _quote(str(root))
    reads = "".join(f'(deny file-read* (subpath "{_quote(p)}"))' for p in deny_read)
    if reads:
        reads += (
            f'(allow file-read* (subpath "{path}"))'  # a later rule wins: root is readable even under a denied path
        )
    profile = (
        "(version 1)(allow default)(deny file-write*)"
        f'(allow file-write* (subpath "{path}") (literal "/dev/null") (literal "/dev/tty")'
        ' (literal "/dev/dtracehelper"))'
        + reads
        + ("(deny network*)" if deny_network else "")
        + ("(deny signal)(allow signal (target self))" if deny_signals else "")
    )
    lib = ctypes.CDLL("libSystem.B.dylib")
    err = ctypes.c_char_p()
    lib.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
    if lib.sandbox_init(profile.encode(), 0, ctypes.byref(err)) != 0:
        raise SandboxUnavailable(f"Seatbelt refused the profile: {(err.value or b'').decode(errors='replace')}")


# Linux Landlock (kernel 5.13+): the same unified syscall numbers on x86_64 and arm64.
_LL_CREATE, _LL_ADD, _LL_RESTRICT = 444, 445, 446
_LL_WRITE_BITS = (1 << 1) | (1 << 4) | (1 << 5) | sum(1 << n for n in range(6, 13))  # write file .. make sym
_LL_REFER, _LL_TRUNCATE = 1 << 13, 1 << 14
_LL_READ_FILE, _LL_READ_DIR = 1 << 2, 1 << 3


def _landlock_abi() -> int:
    if not sys.platform.startswith("linux"):
        return 0
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        return int(libc.syscall(_LL_CREATE, None, 0, 1))  # LANDLOCK_CREATE_RULESET_VERSION
    except (OSError, AttributeError):
        return 0


_LL_NET_BIND_CONNECT = (1 << 0) | (
    1 << 1
)  # ABI 4: handled_access_net, no rule added means every TCP bind/connect refused
_LL_SCOPE_SIGNAL = 1 << 1  # ABI 6: a signal only to a process in the same Landlock domain


def _readable_places(denied: tuple[str, ...]) -> list[Path]:
    """Landlock only grants: to forbid reading some paths, grant reading everything else. Walk down from ``/``; a
    directory with no denied path under or at it is granted whole, one that has is opened and its entries tried in
    turn. A symlink is skipped: the kernel checks the place it points to."""
    forbidden = [Path(os.path.realpath(p)) for p in denied]
    places: list[Path] = []

    def inside(place: Path) -> bool:  # at or under a denied path
        return any(place == f or f in place.parents for f in forbidden)

    def walk(directory: Path) -> None:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            place = Path(entry.path)
            if entry.is_symlink() or inside(place):
                continue
            if any(place in f.parents for f in forbidden):
                walk(place)  # a denied path is below: open this directory
            else:
                places.append(place)

    walk(Path("/"))
    return places


def _landlock_apply(
    root: Path, *, deny_network: bool = False, deny_signals: bool = False, deny_read: tuple[str, ...] = ()
) -> None:
    abi = _landlock_abi()
    if abi < 1:
        raise SandboxUnavailable("Landlock is not available in this kernel")
    if deny_network and abi < 4:
        raise SandboxUnavailable(f"deny_network needs Landlock ABI 4 (kernel 6.7); this kernel has ABI {abi}")
    if deny_signals and abi < 6:
        raise SandboxUnavailable(f"deny_signals needs Landlock ABI 6 (kernel 6.12); this kernel has ABI {abi}")
    handled = _LL_WRITE_BITS | (_LL_REFER if abi >= 2 else 0) | (_LL_TRUNCATE if abi >= 3 else 0)
    reads = _LL_READ_FILE | _LL_READ_DIR
    if deny_read:
        handled |= reads
    libc = ctypes.CDLL(None, use_errno=True)
    # struct landlock_ruleset_attr: handled_access_fs, handled_access_net (ABI 4), scoped (ABI 6); the size says how
    # many fields this call knows, so an older kernel is given only what it understands
    fields = [handled]
    if abi >= 4:
        fields.append(_LL_NET_BIND_CONNECT if deny_network else 0)
    if abi >= 6:
        fields.append(_LL_SCOPE_SIGNAL if deny_signals else 0)
    attr = (ctypes.c_uint64 * len(fields))(*fields)
    fd = libc.syscall(_LL_CREATE, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if fd < 0:
        raise SandboxUnavailable(f"landlock_create_ruleset failed (errno {ctypes.get_errno()})")

    class _Rule(ctypes.Structure):
        _pack_ = 1
        _layout_ = "ms"  # packed either way: 8 + 4 bytes, no padding; named so Python 3.14 does not warn
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    try:
        grants: list[tuple[Path, int]] = [
            (root, handled),
            (Path("/dev/null"), (1 << 1) | (_LL_TRUNCATE if abi >= 3 else 0)),
        ]
        if deny_read:
            for place in _readable_places(deny_read):
                grants.append((place, reads if place.is_dir() else _LL_READ_FILE))
        for place, access in grants:
            try:
                pfd = os.open(place, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue  # a place that vanished or cannot be opened stays unreadable: the safe side
            try:
                rule = _Rule(access, pfd)
                if libc.syscall(_LL_ADD, fd, 1, ctypes.byref(rule), 0) != 0:  # LANDLOCK_RULE_PATH_BENEATH
                    raise SandboxUnavailable(f"landlock_add_rule failed (errno {ctypes.get_errno()})")
            finally:
                os.close(pfd)
        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise SandboxUnavailable("could not set no_new_privs")
        if libc.syscall(_LL_RESTRICT, fd, 0) != 0:
            raise SandboxUnavailable(f"landlock_restrict_self failed (errno {ctypes.get_errno()})")
    finally:
        os.close(fd)  # the restriction stays on the process; only the ruleset handle goes


def _backend() -> tuple[str, Callable[[Path], None]] | None:
    """The confinement this machine offers, or ``None``. The one place that decides; tests replace it."""
    if os.name != "posix" or not hasattr(os, "fork"):
        return None
    system = platform.system()
    if system == "Darwin":
        try:
            ctypes.CDLL("libSystem.B.dylib").sandbox_init  # noqa: B018  (the file is in the dyld cache, not on disk)
        except (OSError, AttributeError):
            return None
        return "seatbelt", _seatbelt_apply
    if system == "Linux" and _landlock_abi() >= 1:
        return "landlock", _landlock_apply
    return None


# ---------------------------------------------------------------------------------------------------------------


class ConfinedSandbox:
    """The body runs in a child process that cannot write outside ``root`` (the kernel refuses), with ``root`` as
    its working directory, ``MAS_EXECUTE_ROOT`` and ``TMPDIR`` (``root/.tmp``) set.

    ``confines_writes`` is True on an instance that has a backend; without one the constructor raises
    ``SandboxUnavailable``, so an unconfined run never happens under this name. Optional ``timeout_s`` kills a body
    that runs too long; ``max_memory_bytes`` caps its address space (Linux only; refused elsewhere, never ignored).
    ``deny_network`` makes the kernel refuse every network operation of the body (Seatbelt; Landlock needs ABI 4,
    kernel 6.7) and declares ``confines_network``; ``deny_signals`` refuses a signal to any process but the body
    (Seatbelt; Landlock needs ABI 6, kernel 6.12) and declares ``confines_processes``;
    ``deny_read`` (a list of paths) makes the kernel refuse every read under them (root stays readable) and declares
    ``confines_reads``. A backend that cannot do what was asked raises ``SandboxUnavailable``: an option is refused,
    never ignored.

    Limits of the model: the body runs in a copy of the process, so what it changes in memory (module state, objects
    the host holds) is not seen by the host. Its outcome comes back as JSON, never as pickle (the parent does not
    unpickle bytes a confined body controls): a result that JSON can encode arrives as the JSON value (a tuple becomes
    a list, a dict key a string); any other part of it arrives as its ``repr``. An exception arrives as its type name
    and message and is rebuilt only if it is a builtin exception type (or this module's ``SandboxUnavailable`` or
    ``SandboxTimeout``); any other type becomes a ``RuntimeError`` that names the original. Reads are
    confined only for the paths of ``deny_read``; the network and signals only when ``deny_network`` and
    ``deny_signals`` are asked for.
    """

    name = "confined"
    isolates = True  # the body runs in a place of its own
    confines_writes = False  # becomes True on an instance once a backend is active
    confines_network = False  # True on an instance made with deny_network
    confines_processes = False  # True on an instance made with deny_signals
    confines_reads = False  # True on an instance made with deny_read
    denied_reads: tuple[str, ...] = ()  # the paths of deny_read, absolute: what the kit tries to read
    runs_in_process = False  # the body runs in a forked child: the kit does not check what reads host memory

    def __init__(
        self,
        root: str | Path,
        *,
        timeout_s: float | None = None,
        max_memory_bytes: int | None = None,
        deny_network: bool = False,
        deny_signals: bool = False,
        deny_read: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        found = _backend()
        if found is None:
            raise SandboxUnavailable(
                f"execute sandbox 'confined' cannot confine writes on this machine "
                f"({platform.system() or 'unknown OS'}): "
                "it needs macOS (Seatbelt) or Linux with Landlock (kernel 5.13+). It will not run unconfined; "
                "choose another sandbox or run on a supported host."
            )
        self.backend, apply = found
        denied: tuple[str, ...] = ()
        if deny_read:
            if isinstance(deny_read, str) or not all(isinstance(p, str) and p.strip() for p in deny_read):
                raise ValueError(f"deny_read must be a list of paths, got {deny_read!r}")
            denied = tuple(os.path.abspath(os.path.expanduser(p)) for p in deny_read)
        extras: dict[str, Any] = {}
        if deny_network or deny_signals:
            extras.update(deny_network=deny_network, deny_signals=deny_signals)
        if denied:
            extras["deny_read"] = denied
        self._apply = (lambda root: apply(root, **extras)) if extras else apply
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".tmp").mkdir(exist_ok=True)
        self._real_root = Path(os.path.realpath(self.root))
        limits: dict[str, float] = {}
        if timeout_s is not None:
            if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or timeout_s <= 0:
                raise ValueError(f"timeout_s must be a positive number, got {timeout_s!r}")
            limits["timeout_s"] = float(timeout_s)
        if max_memory_bytes is not None:
            if not isinstance(max_memory_bytes, int) or isinstance(max_memory_bytes, bool) or max_memory_bytes <= 0:
                raise ValueError(f"max_memory_bytes must be a positive integer, got {max_memory_bytes!r}")
            if not sys.platform.startswith("linux"):
                raise SandboxUnavailable("max_memory_bytes is only enforced on Linux; it is refused here, not ignored")
            limits["max_memory_bytes"] = int(max_memory_bytes)
        self.limits = limits  # always present: empty when no limit is set
        self.confines_writes = True
        if deny_network:
            self.confines_network = True
        if deny_signals:
            self.confines_processes = True
        if denied:
            self.confines_reads = True
            self.denied_reads = denied
        self._timeout = limits.get("timeout_s")
        self._memory = limits.get("max_memory_bytes")

    # -- child side -----------------------------------------------------------------------------------------------

    def _child(self, wfd: int, fn: Callable[[], Any], is_async: bool) -> None:
        global _IN_CHILD
        code = 1
        try:
            try:
                os.chdir(self._real_root)
                tmp = str(self._real_root / ".tmp")
                tempfile.tempdir = tmp  # the forked child's own temp dir: tempfile reads this before any environment
                if self._memory is not None:
                    import resource

                    resource.setrlimit(resource.RLIMIT_AS, (self._memory, self._memory))
                self._apply(self._real_root)  # a failure here means the body does not run
                _IN_CHILD = True
                with hostenv.overlay({_ROOT_KEY: str(self.root), "TMPDIR": tmp}):
                    value = _run_async_in_thread(fn) if is_async else fn()
                payload = _encode_ok(value)
            except BaseException as exc:  # noqa: BLE001  (every outcome goes back to the caller)
                payload = _encode_err(exc)
            with os.fdopen(wfd, "wb") as out:
                out.write(payload)
            code = 0
        finally:
            os._exit(code)

    # -- parent side ----------------------------------------------------------------------------------------------

    def _spawn(self, fn: Callable[[], Any], is_async: bool) -> tuple[int, int]:
        rfd, wfd = os.pipe()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # fork in a threaded process: the child runs alone
            pid = os.fork()
        if pid == 0:
            os.close(rfd)
            try:
                os.setpgid(0, 0)  # its own process group: a timeout kills the body and what it started
            except OSError:
                pass
            self._child(wfd, fn, is_async)
        os.close(wfd)
        try:
            os.setpgid(pid, pid)  # also from the parent, so the group exists before the first kill can run
        except OSError:
            pass  # the child already did it, or has already ended
        return pid, rfd

    def _collect(self, pid: int, rfd: int) -> Any:
        chunks: list[bytes] = []
        deadline = None if self._timeout is None else time.monotonic() + self._timeout
        timed_out = False
        sel = selectors.DefaultSelector()
        sel.register(rfd, selectors.EVENT_READ)
        try:
            while True:
                wait = None if deadline is None else max(0.0, deadline - time.monotonic())
                ready = sel.select(wait)  # poll or kqueue: select() refuses a descriptor above 1023
                if not ready:
                    timed_out = True
                    _kill_group(pid)
                    break
                data = os.read(rfd, 1 << 16)
                if not data:
                    break
                chunks.append(data)
        finally:
            sel.close()
            os.close(rfd)
            _, status = os.waitpid(pid, 0)
        if timed_out:
            raise SandboxTimeout(f"confined body exceeded {self._timeout:g} s and was killed")
        blob = b"".join(chunks)
        if not blob:
            how = f"signal {os.WTERMSIG(status)}" if os.WIFSIGNALED(status) else f"exit {os.WEXITSTATUS(status)}"
            raise RuntimeError(f"confined body process ended without a result ({how})")
        return _decode(blob)

    def run(self, fn: Callable[[], T], *, tool_name: str = "") -> T:
        if _IN_CHILD:
            return fn()
        pid, rfd = self._spawn(fn, False)
        return self._collect(pid, rfd)

    async def arun(self, fn: Callable[[], Any], *, tool_name: str = "") -> Any:
        if _IN_CHILD:
            return await fn()
        pid, rfd = self._spawn(fn, True)
        try:
            return await asyncio.to_thread(self._collect, pid, rfd)
        except asyncio.CancelledError:
            _kill_group(pid)  # nobody awaits the outcome any more: the child must not outlive the call
            raise


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_async_in_thread(fn: Callable[[], Any]) -> Any:
    """Run ``fn()`` on a fresh loop in a thread of its own: the forked child still carries the host's running loop in
    this thread, and a loop is only refused where one is running in the same thread."""
    box: list[tuple[bool, Any]] = []

    def go() -> None:
        try:
            box.append((True, asyncio.run(fn())))
        except BaseException as exc:  # noqa: BLE001
            box.append((False, exc))

    ctx = contextvars.copy_context()
    t = new_thread(ctx.run, args=(go,), daemon=True)
    t.start()
    t.join()
    ok, value = box[0]
    if not ok:
        raise value
    return value


def _encode_ok(value: Any) -> bytes:
    """JSON for the result; a part JSON cannot encode is replaced by its ``repr``."""
    try:
        return json.dumps({"ok": value}, default=repr).encode()
    except (TypeError, ValueError):  # a key that is not a string, a cycle
        return json.dumps({"ok": repr(value)}).encode()


def _encode_err(exc: BaseException) -> bytes:
    def shown(a: Any) -> Any:
        return a if isinstance(a, (str, int, float, bool, type(None))) else repr(a)

    return json.dumps({"err": [type(exc).__name__, str(exc), [shown(a) for a in exc.args]]}).encode()


def _rebuild(name: str, message: str, args: list[Any]) -> BaseException:
    """An exception from its type name, only if that name is an allowlisted type; otherwise a ``RuntimeError``."""
    cls: Any = {"SandboxUnavailable": SandboxUnavailable, "SandboxTimeout": SandboxTimeout}.get(name)
    if cls is None:
        found = getattr(builtins, name, None)
        if isinstance(found, type) and issubclass(found, BaseException) and found.__module__ == "builtins":
            cls = found
    if cls is not None:
        try:
            return cls(*args)
        except Exception:  # noqa: BLE001  (a type with a constructor of its own shape)
            try:
                return cls(message)
            except Exception:  # noqa: BLE001
                pass
    return RuntimeError(f"confined body raised {name}: {message}")


def _decode(blob: bytes) -> Any:
    try:
        data = json.loads(blob)
        if not isinstance(data, dict) or len(data) != 1:
            raise ValueError("not a result")
        if "ok" in data:
            return data["ok"]
        name, message, args = data["err"]
        if not (isinstance(name, str) and isinstance(message, str) and isinstance(args, list)):
            raise ValueError("not an error")
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"confined body process sent back an unreadable result ({exc})") from None
    raise _rebuild(name, message, args)


__all__ = ["ConfinedSandbox", "SandboxTimeout", "SandboxUnavailable"]
