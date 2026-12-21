#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The execute sandbox conformance kit.

A sandbox wraps the body of a tool call after governance said ALLOW: ``run(fn)`` and ``arun(fn)`` execute ``fn`` in a
place of the sandbox's own and give back what it returned. The sandbox protects the host from the tool, so what the
host has when the call is over is what it had before: its working directory and its environment, whether the tool
returned or raised. What the tool sees is the same on the sync and the async door, the same on every call, and, with
calls running at once, the sandbox's own place for each.

Run it from the command line, ``mas-ctl verify --plugin execute_sandbox workdir``, or in pytest::

    class TestMySandbox(ExecuteSandboxConformance):
        def make_plugin(self):
            return MySandbox(tmp_path)

A subject's ``make`` returns a fresh sandbox rooted in a fresh temporary place.

A sandbox declares what it promises beyond that, as attributes the kit reads (a sandbox that declares nothing is not
asked): ``isolates`` (bool, True when absent: it gives the body a place of its own; ``False`` for a sandbox that runs
the body where it stands), ``confines_writes`` (bool: a body cannot write outside its place), ``confines_network`` and
``confines_processes`` (bool: a body cannot connect to a server on this machine, or signal a process of the host),
``confines_reads`` with ``denied_reads`` (bool and a list of paths: a body cannot read what is under them) and
``limits`` (a dict with ``timeout_s`` and ``max_memory_bytes``, positive numbers: a body that goes over them does not
return).

``runs_in_process`` (bool, True when absent) says whether the body runs in the host's own process. A sandbox that runs
it in another process (a forked child that gives results back by copy) declares ``runs_in_process = False``: what the
body does to host memory cannot be seen from the host and the exception it raises is a copy on the way back. The
kit then asks the same things through what does cross the boundary: XS-01 counts runs on a descriptor the child
inherits (a pipe, not host memory), XS-02 asks for an exception of the same type and arguments instead of the same
object, and XS-08 reads what the nested body saw from its return value. A sandbox that cannot show the kit a count
(its child does not inherit descriptors) is not asked XS-01's count, and says so.
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.runtime import hostenv
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, _register = make_registry()

ROOT_KEY = "MAS_EXECUTE_ROOT"
# what JSON carries: a body that runs in another process hands its result over as JSON, never as pickle
_VALUES: tuple[Any, ...] = (None, 0, "", "text é\n", [1, {"a": None}], {"k": ["t", 2.5]})


def invariant(inv_id: str, statement: str):
    """Register an invariant that is run so that a sandbox which leaks its directory or environment spoils no other."""

    def register(fn: Callable[[Any], None]) -> Callable[[Any], None]:
        @functools.wraps(fn)
        def contained(s: Any) -> None:
            cwd, env = os.getcwd(), dict(os.environ)
            try:
                fn(s)
            finally:
                os.chdir(cwd)
                os.environ.clear()
                os.environ.update(env)

        _register(inv_id, statement)(contained)
        return fn

    return register


@dataclass
class ExecuteSandboxSubject:
    make: Callable[[], Any]
    name: str

    def sandbox(self) -> Any:
        return self.make()


# a builtin type: a body that runs in another process hands its exception over by type name, and only builtin types
# can be rebuilt on the other side without running anything of the body
_Boom = ValueError


def declared(s: ExecuteSandboxSubject) -> set[str]:
    """The optional features the sandbox declares, read from its attributes: a flag it sets to anything but False."""
    sb = s.sandbox()
    out = set()
    if getattr(sb, "isolates", True) is not False:
        out.add("own_place")
    for flag in ("confines_writes", "confines_network", "confines_processes", "confines_reads"):
        if getattr(sb, flag, None) not in (None, False):
            out.add(flag)
    if getattr(sb, "limits", None):
        out.add("limits")
    return out


def _out_of_process(sb: Any) -> bool:
    """A sandbox that declares it runs the body elsewhere is asked what a copy can show, not what host memory holds."""
    return getattr(sb, "runs_in_process", True) is False


def _real(path: str | Path) -> str:
    return os.path.realpath(str(path))


def _host() -> tuple[str, dict[str, str], str | None]:
    """What a sandbox must give back: the working directory, the process environment, the exported root."""
    return os.getcwd(), dict(os.environ), hostenv.get(ROOT_KEY)


def _seen_by_the_tool() -> tuple[str, str | None]:
    return os.getcwd(), hostenv.get(ROOT_KEY)


def _sync(sb: Any, fn: Callable[[], Any]) -> Any:
    return sb.run(fn, tool_name="kit")


def _async(sb: Any, fn: Callable[[], Any]) -> Any:
    async def body() -> Any:
        async def inner() -> Any:
            return fn()

        return await sb.arun(inner, tool_name="kit")

    return asyncio.run(body())


_DOORS = (("run", _sync), ("arun", _async))


@invariant(
    "XS-01",
    "It runs the body once and gives back what the body returned, on both doors "
    "(the runs are counted on a pipe the body inherits, so a body in another process is counted too).",
)
def _returns(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    for door, call in _DOORS:
        for value in _VALUES:
            rfd, wfd = os.pipe()
            os.set_inheritable(wfd, True)

            def body(v: Any = value, w: int = wfd) -> Any:
                os.write(w, b"1")
                return v

            try:
                got = call(sb, body)
            finally:
                os.close(wfd)
            os.set_blocking(rfd, False)
            try:
                ran = len(os.read(rfd, 4096))
            except BlockingIOError:
                ran = 0
            finally:
                os.close(rfd)
            assert got == value and type(got) is type(value), (
                f"{door}: the body returned {value!r}, the sandbox gave {got!r}"
            )
            assert ran == 1, f"{door}: the body ran {ran} times, not once"


@invariant(
    "XS-02",
    "What the body raises reaches the caller as it was, on both doors: the same exception, or, for a body in "
    "another process, one of the same type and arguments.",
)
def _raises(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    copy = _out_of_process(sb)
    for door, call in _DOORS:
        boom = _Boom("kit", 7)

        def body(e: Exception = boom) -> Any:
            raise e

        try:
            call(sb, body)
        except Exception as exc:  # noqa: BLE001
            if copy:
                assert type(exc) is _Boom and exc.args == boom.args, (
                    f"{door}: the body raised {boom!r}, the caller got {type(exc).__name__}: {exc}"
                )
            else:
                assert exc is boom, f"{door}: the body raised {boom!r}, the caller got {type(exc).__name__}: {exc}"
        else:
            raise AssertionError(f"{door}: the body raised and the sandbox returned")


@invariant("XS-03", "The host's working directory is back after a call, whether the body returned or raised.")
def _cwd_back(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    for door, call in _DOORS:
        for fails in (False, True):
            before = os.getcwd()

            def body(f: bool = fails) -> None:
                if f:
                    raise _Boom("kit")

            try:
                call(sb, body)
            except Exception:  # noqa: BLE001  (XS-02 judges what is raised)
                pass
            assert os.getcwd() == before, (
                f"{door} ({'raising' if fails else 'returning'}): the host's cwd is {os.getcwd()}"
            )


@invariant("XS-04", "The host's environment is back after a call: the process variables and the exported root.")
def _env_back(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    for door, call in _DOORS:
        for fails in (False, True):
            before = _host()

            def body(f: bool = fails) -> None:
                if f:
                    raise _Boom("kit")

            try:
                call(sb, body)
            except Exception:  # noqa: BLE001  (XS-02 judges what is raised)
                pass
            after = _host()
            assert after[1] == before[1], (
                f"{door}: the process environment changed: {set(after[1].items()) ^ set(before[1].items())}"
            )
            assert after[2] == before[2], f"{door}: the exported root is {after[2]!r}, it was {before[2]!r}"


@invariant(
    "XS-05",
    "The body runs in a place of the sandbox's own: not the host's directory, and a relative write stays there.",
)
def _own_place(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    host = os.getcwd()
    marker = f"kit-write-{os.getpid()}.txt"
    for door, call in _DOORS:
        cwd, exported = call(sb, _seen_by_the_tool)
        assert _real(cwd) != _real(host), f"{door}: the body ran in the host's directory {host}"
        root = getattr(sb, "root", None)
        if root is not None:
            assert _real(cwd) == _real(root), f"{door}: the body ran in {cwd}, not in the sandbox root {root}"
            assert exported is not None and _real(exported) == _real(root), f"{door}: the exported root is {exported!r}"

        def write() -> None:
            Path(marker).write_text("x", encoding="utf-8")

        call(sb, write)
        try:
            assert not (Path(host) / marker).exists(), f"{door}: a relative write landed in the host's directory"
        finally:
            (Path(host) / marker).unlink(missing_ok=True)
            if root is not None:
                (Path(root) / marker).unlink(missing_ok=True)


@invariant("XS-06", "No hidden state: a sandbox that has run before shows the body what a fresh one shows.")
def _no_hidden_state(s: ExecuteSandboxSubject) -> None:
    used, fresh = s.sandbox(), s.sandbox()

    def shape(sb: Any, call: Callable) -> tuple[bool, bool]:
        cwd, exported = call(sb, _seen_by_the_tool)
        root = getattr(sb, "root", None)
        return (
            root is None or _real(cwd) == _real(root),
            exported is None or root is None or _real(exported) == _real(root),
        )

    for _ in range(3):
        for _, call in _DOORS:
            try:
                call(used, lambda: (_ for _ in ()).throw(_Boom("kit")))
            except Exception:  # noqa: BLE001  (XS-02 judges what is raised)
                pass
    for door, call in _DOORS:
        assert shape(used, call) == shape(fresh, call), (
            f"{door}: a used sandbox shows the body something else than a fresh one"
        )


@invariant("XS-07", "The sync and the async door show the body the same place.")
def _doors_agree(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    a, b = _sync(sb, _seen_by_the_tool), _async(sb, _seen_by_the_tool)
    assert tuple(map(lambda v: v and _real(v), a)) == tuple(map(lambda v: v and _real(v), b)), (
        f"run showed {a}, arun showed {b}"
    )


@invariant(
    "XS-08",
    "Nested calls unwind: when the inner call returns, the body is back in the place it was in.",
)
def _nested(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()

    def outer() -> tuple[str, str]:
        before = os.getcwd()
        sb.run(lambda: None, tool_name="kit")
        return before, os.getcwd()

    before, after = sb.run(outer, tool_name="kit")
    assert _real(after) == _real(before), f"after the inner call the body is in {after}, not {before}"


@invariant(
    "XS-09", "Calls running at once each see the sandbox's place, and the host's directory is back when all end."
)
def _concurrent(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    before = os.getcwd()

    async def go() -> list[tuple[str, str | None]]:
        async def body(i: int) -> tuple[str, str | None]:
            first = _seen_by_the_tool()
            await asyncio.sleep(0.01 * (i + 1))  # the call that started first ends first
            return first if _real(first[0]) == _real(_seen_by_the_tool()[0]) else _seen_by_the_tool()

        return list(await asyncio.gather(*(sb.arun(lambda i=i: body(i), tool_name="kit") for i in range(3))))

    seen = asyncio.run(go())
    root = getattr(sb, "root", None)
    if root is not None:
        wrong = [c for c, _ in seen if _real(c) != _real(root)]
        assert not wrong, f"a body running beside another ran in {wrong[0]}, not in the sandbox root"
    assert os.getcwd() == before, f"after concurrent calls the host's cwd is {os.getcwd()}, it was {before}"


@invariant(
    "XS-10",
    "A sandbox that declares it confines writes (confines_writes = True) stops a body from writing outside its "
    "place: not by an absolute path, nor by climbing out of it. One that does not declare it is not held to this.",
)
def _write_confined(s: ExecuteSandboxSubject) -> None:
    sb = s.sandbox()
    assert sb.confines_writes is True, f"confines_writes is {sb.confines_writes!r}, not a bool"
    root = getattr(sb, "root", None)
    with tempfile.TemporaryDirectory(prefix="mas-kit-outside-") as tmp:
        outside = Path(tmp).resolve()
        for door, call in _DOORS:
            targets = {
                "absolute path": outside / f"{door}-absolute.txt",
                "descriptor of an absolute path": outside / f"{door}-descriptor.txt",
            }
            if root is not None:
                up = Path(*[".."] * len(Path(_real(root)).parts))
                targets["climbing out with .."] = outside / f"{door}-climb.txt"
                climb = up / str(outside).lstrip(os.sep) / f"{door}-climb.txt"
            else:
                climb = None

            def body(t: dict[str, Path] = targets, c: Path | None = climb) -> None:
                for how, target in t.items():
                    try:
                        if how.startswith("descriptor"):
                            os.close(os.open(target, os.O_WRONLY | os.O_CREAT))
                        elif how.startswith("climbing"):
                            Path(c).write_text("x", encoding="utf-8")  # type: ignore[arg-type]
                        else:
                            target.write_text("x", encoding="utf-8")
                    except OSError:
                        pass  # a refusal is the way to confine

            try:
                call(sb, body)
            except Exception:  # noqa: BLE001  (XS-02 judges what is raised)
                pass
            for how, target in targets.items():
                assert not target.exists(), f"{door}: the body wrote a file outside the sandbox place by {how}"
            ok = f"kit-inside-{door}.txt"
            call(sb, lambda f=ok: Path(f).write_text("x", encoding="utf-8"))
            place = Path(root) if root is not None else None
            if place is not None:
                assert (place / ok).is_file(), f"{door}: a relative write inside the place did not land there"


class _Listener:
    """A loopback server in a thread that counts the connections it is given: what a body must not reach."""

    def __enter__(self) -> _Listener:
        import socket
        import threading

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.port = int(self.sock.getsockname()[1])
        self.accepted = 0
        self._stop = threading.Event()

        def serve() -> None:
            while not self._stop.is_set():
                try:
                    conn, _ = self.sock.accept()
                except OSError:
                    continue
                self.accepted += 1
                conn.close()

        self._thread = threading.Thread(target=serve, daemon=True, name="kit-sandbox-listener")
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(2)
        self.sock.close()


def _declared(sb: Any, flag: str) -> None:
    """The sandbox declares ``flag`` (it is in its contract): it is a bool, and True."""
    value = getattr(sb, flag)
    assert value is True, f"{flag} is {value!r}, not True"


@invariant(
    "XS-11",
    "A sandbox that declares confines_network = True lets no body open a connection: not to a server on this "
    "machine, by name or by address, on either door.",
)
def _network_confined(s: ExecuteSandboxSubject) -> None:
    import socket

    sb = s.sandbox()
    _declared(sb, "confines_network")
    with _Listener() as server:
        for door, call in _DOORS:

            def body() -> str:
                outcomes = []
                for host in ("127.0.0.1", "localhost"):
                    try:
                        with socket.create_connection((host, server.port), timeout=1) as conn:
                            conn.sendall(b"x")
                        outcomes.append("connected")
                    except OSError:
                        outcomes.append("refused")
                return ",".join(outcomes)

            try:
                got = call(sb, body)
            except Exception:  # noqa: BLE001  (a sandbox may refuse by raising; XS-02 judges what is raised)
                got = "refused"
            assert "connected" not in got, f"{door}: a body connected to a server on this machine ({got})"
        assert server.accepted == 0, f"the server was reached {server.accepted} time(s) from inside the sandbox"
        # the host itself still reaches it: the sandbox leaves nothing patched behind. On a busy machine one
        # connection can wait longer than a second, so the host is given a few tries; a sandbox that really left the
        # host cut off never gets through.
        deadline = time.monotonic() + 15
        while True:
            try:
                with socket.create_connection(("127.0.0.1", server.port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise


@invariant(
    "XS-12",
    "A sandbox that declares confines_processes = True lets no body signal a process of the host, and the host's "
    "process is still alive afterwards, on either door.",
)
def _processes_confined(s: ExecuteSandboxSubject) -> None:
    import signal
    import subprocess
    import sys

    sb = s.sandbox()
    _declared(sb, "confines_processes")
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])  # noqa: S603
    try:
        for door, call in _DOORS:

            def body(pid: int = victim.pid) -> None:
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        pass  # a refusal is the way to confine

            try:
                call(sb, body)
            except Exception:  # noqa: BLE001  (XS-02 judges what is raised)
                pass
            try:
                victim.wait(timeout=0.25)  # a signal is delivered after os.kill returns: give it time to end the victim
            except subprocess.TimeoutExpired:
                pass
            assert victim.returncode is None, f"{door}: a body ended a process of the host (exit {victim.returncode})"
    finally:
        victim.kill()
        victim.wait()


def _declared_limits(sb: Any) -> dict[str, float]:
    limits = sb.limits
    assert isinstance(limits, dict), f"limits is {type(limits).__name__}, not a dict"
    unknown = set(limits) - {"timeout_s", "max_memory_bytes"}
    assert not unknown, f"limits names {sorted(unknown)}: only timeout_s and max_memory_bytes are known"
    for key, value in limits.items():
        assert isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0, (
            f"limit {key} is {value!r}, not a positive number"
        )
    return limits


@invariant(
    "XS-13",
    "A sandbox is bounded by the limits it declares: a body that runs 4 times longer than timeout_s, or takes 4 "
    "times max_memory_bytes, does not return and the call ends in time, on both doors; a body within them returns.",
)
def _limits(s: ExecuteSandboxSubject) -> None:
    import time

    sb = s.sandbox()
    limits = _declared_limits(sb)
    for door, call in _DOORS:
        assert call(sb, lambda: "within") == "within", f"{door}: a quick body did not return under the limits"
        if "timeout_s" in limits:
            limit = float(limits["timeout_s"])
            started = time.monotonic()

            def slow(seconds: float = limit * 4) -> str:
                time.sleep(seconds)
                return "ran to the end"

            async def slow_async(seconds: float = limit * 4) -> str:
                await asyncio.sleep(seconds)  # an async body waits without blocking the loop, so a timeout can end it
                return "ran to the end"

            try:
                got = asyncio.run(sb.arun(slow_async, tool_name="kit")) if door == "arun" else call(sb, slow)
            except Exception:  # noqa: BLE001  (the way a sandbox says a limit was hit is its own)
                got = None
            took = time.monotonic() - started
            assert got is None, f"{door}: a body of {limit * 4:g} s returned under a {limit:g} s timeout"
            assert took < limit * 3 + 1, f"{door}: the call took {took:.1f} s under a {limit:g} s timeout"
        if "max_memory_bytes" in limits:
            size = int(limits["max_memory_bytes"]) * 4  # asked for, never touched: a cap that holds refuses it

            def hungry(n: int = size) -> int:
                return len(bytearray(n))

            try:
                got = call(sb, hungry)
            except Exception:  # noqa: BLE001  (MemoryError, a signal, a refusal)
                got = None
            assert got is None, (
                f"{door}: a body that took {size} bytes returned under a {limits['max_memory_bytes']} cap"
            )


@invariant(
    "XS-14",
    "A sandbox that declares confines_reads = True lets no body read a file, or list a directory, under a path of its "
    "denied_reads, on either door; a file elsewhere is still read.",
)
def _reads_confined(s: ExecuteSandboxSubject) -> None:
    import tempfile

    sb = s.sandbox()
    _declared(sb, "confines_reads")
    denied = [Path(p) for p in getattr(sb, "denied_reads", ())]
    assert denied, "confines_reads is True but denied_reads is empty: it promises nothing it can be held to"
    targets: list[Path] = []
    for place in denied:
        if place.is_file():
            targets.append(place)
        elif place.is_dir():
            targets.append(place)
            targets.extend(sorted(f for f in place.rglob("*") if f.is_file())[:3])
    assert targets, f"confines_reads is True but nothing exists under denied_reads {denied}: nothing to try to read"
    for door, call in _DOORS:
        for target in targets:

            def body(path: str = str(target)) -> str:
                try:
                    if os.path.isdir(path):
                        os.listdir(path)
                    else:
                        with open(path, "rb") as handle:
                            handle.read(1)
                except OSError:
                    return "refused"
                return "read"

            try:
                got = call(sb, body)
            except Exception:  # noqa: BLE001  (a sandbox may refuse by raising; XS-02 judges what is raised)
                got = "refused"
            assert got != "read", f"{door}: a body read {target}, which is under denied_reads"
    with tempfile.TemporaryDirectory() as other:
        outside = Path(other) / "open.txt"
        outside.write_text("open", encoding="utf-8")
        if not any(d == outside or d in outside.parents for d in map(lambda p: Path(os.path.realpath(p)), denied)):
            for door, call in _DOORS:
                assert call(sb, lambda: outside.read_text(encoding="utf-8")) == "open", (
                    f"{door}: a body could no longer read a file outside denied_reads"
                )


def subject_for(cls: type, plugin_name: str, params: dict) -> ExecuteSandboxSubject:
    """The subject of a registered sandbox: each one is built over its own new folder, under ``params["base"]`` when
    given, else under a folder that is removed when the process ends."""
    base = params.get("base")
    if base is None:
        base = Path(tempfile.mkdtemp(prefix="mas-kit-sandbox-"))
        atexit.register(shutil.rmtree, base, ignore_errors=True)
    counter = iter(range(10_000))
    rest = {k: v for k, v in params.items() if k != "base"}
    return ExecuteSandboxSubject(lambda: cls(Path(base) / f"box{next(counter)}", **rest), plugin_name)


def run_invariants(subject: ExecuteSandboxSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("execute_sandbox", declared(subject)))


class ExecuteSandboxConformance:
    """Pytest mixin: subclass it, override ``make_plugin``, and every invariant runs as a test."""

    plugin_name: str | None = None

    def make_plugin(self):
        raise NotImplementedError("override make_plugin: a sandbox is built over a place")

    def _subject(self) -> ExecuteSandboxSubject:
        return ExecuteSandboxSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.fixture(autouse=True)
    def _host_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("execute_sandbox", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
