#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The agent loop conformance kit.

An agent loop takes a task from a host (an A2A listener, a lab run) and returns a reply: ``run(task) -> LoopReply``
blocks, and a host calls it from a worker thread; ``close()`` releases what the loop holds and is safe to call twice.
When the loop cannot complete the task it raises ``LoopError``, and only that. This kit drives a loop whose harness
echoes the task text, and asks what a host relies on: the reply has the contract's shape, the text arrives whole
whatever it holds, the conversation id is kept, the loop keeps nothing between tasks, tasks that run at once do not
mix, a failure is a ``LoopError`` that does not carry the caller's headers, and close can be called any time.

Run it from the command line, ``mas-ctl verify --plugin agent_loop stdio-harness``, or in pytest::

    class TestMyLoop(AgentLoopConformance):
        def make_plugin(self):
            return MyLoop(echo_harness)

The subject's ``make`` returns a loop over a harness that answers with the text of the task. ``make_failing``, when
given, returns a loop whose harness fails; without it the invariants about failure are not checked.
``make_env(env)``, when given, returns a loop that starts its harness with exactly ``env`` and whose harness answers
with its own environment as JSON text; without it the invariant about the harness environment is not checked.
``make_hostile(mode)``, when given, returns ``(loop, deadline_s)``, a loop built with small caps over a harness that
misbehaves as ``mode`` says (``hang``: never answers, ``flood``: never stops writing, ``oversize``: the task is over
the loop's size cap) and the longest, in seconds, the loop promises to take before it fails; ``None`` for a mode the
loop has no cap for. Without any, the invariant about bounds is not checked. ``binding``, when given, is the
``{type, params}`` a spec names the loop by, so the host's own way of building a loop is checked too.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.runtime.boundary.loop import LoopError, LoopReply, LoopTask
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

SECRET = "Bearer sk-kit-secret-2c9e41"
_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# what a task may hold: plain, empty, lines, escapes, accents, a long text
_TEXTS = ("hello", "", "line one\nline two\n", "back\\slash and \\n literal", "tab\there", "é日本語 ☃", "x" * 50_000)


@dataclass
class AgentLoopSubject:
    make: Callable[[], Any]
    name: str
    make_failing: Callable[[], Any] | None = None
    make_env: Callable[[dict[str, str]], Any] | None = None
    make_hostile: Callable[[str], tuple[Any, float] | None] | None = None
    binding: dict[str, Any] | None = None
    # what the loop class DECLARES (``USES`` holding ``process.start``): True, the loop starts a process and is held to
    # the environment it gives it; False or None, it starts none or declares nothing, and has no environment of its own
    starts_process: bool | None = None
    # the loop class, to read its declaration (``USES``) from
    cls: type | None = None

    def loop(self) -> Any:
        return self.make()


def _task(text: str, **kw: Any) -> LoopTask:
    return LoopTask(text=text, **kw)


@invariant("AL-01", "It has a hyphenated loop id that is its registered name, and run and close.")
def _identity(s: AgentLoopSubject) -> None:
    loop = s.loop()
    try:
        loop_id = loop.loop_id
        assert isinstance(loop_id, str) and _ID.fullmatch(loop_id), (
            f"loop_id {loop_id!r} is not a hyphenated lower-case id"
        )
        assert loop_id == s.name, f"loop_id {loop_id!r} is not the registered name {s.name!r}"
        assert callable(getattr(loop, "run", None)) and callable(getattr(loop, "close", None)), (
            "run or close is missing"
        )
    finally:
        loop.close()


@invariant("AL-02", "A reply is a LoopReply: text and context id are strings, artifacts and events tuples of dicts.")
def _reply_shape(s: AgentLoopSubject) -> None:
    loop = s.loop()
    try:
        for text in _TEXTS[:4]:
            reply = loop.run(_task(text, context_id="ctx-1", turn_id="t-1", caller="kit"))
            assert isinstance(reply, LoopReply), f"run returned a {type(reply).__name__}, not a LoopReply"
            assert isinstance(reply.text, str) and isinstance(reply.context_id, str), (
                "text or context_id is not a string"
            )
            assert isinstance(reply.task_state, str), "task_state is not a string"
            for name in ("artifacts", "events"):
                value = getattr(reply, name)
                assert isinstance(value, tuple) and all(isinstance(v, dict) for v in value), (
                    f"{name} is not a tuple of dicts"
                )
            assert isinstance(reply.stream, tuple), "stream is not a tuple"
    finally:
        loop.close()


@invariant("AL-03", "The task text reaches the harness whole and the reply text comes back whole, for any text.")
def _fidelity(s: AgentLoopSubject) -> None:
    loop = s.loop()
    try:
        for text in _TEXTS:
            got = loop.run(_task(text, context_id="ctx-1")).text
            assert got == text, (
                f"the harness was given {text[:40]!r} ({len(text)} chars) and the reply is {got[:40]!r} ({len(got)})"
            )
    finally:
        loop.close()


@invariant("AL-04", "The conversation id of the task is the one of the reply.")
def _context_kept(s: AgentLoopSubject) -> None:
    loop = s.loop()
    try:
        for ctx in ("ctx-1", "c" * 200, "é-ctx"):
            got = loop.run(_task("hi", context_id=ctx)).context_id
            assert got == ctx, f"the task was in conversation {ctx[:20]!r} and the reply says {got[:20]!r}"
    finally:
        loop.close()


@invariant("AL-05", "No hidden state: after other tasks, and a failure, a task gets the reply a fresh loop gives.")
def _no_hidden_state(s: AgentLoopSubject) -> None:
    used, fresh = s.loop(), s.loop()
    try:
        for i in range(4):
            used.run(_task(f"other {i}", context_id=f"other-{i}"))
        for text in _TEXTS[:5]:
            assert used.run(_task(text, context_id="ctx-1")) == fresh.run(_task(text, context_id="ctx-1")), (
                f"a loop that has run other tasks answers {text[:30]!r} differently from a fresh one"
            )
    finally:
        used.close()
        fresh.close()


@invariant("AL-06", "Tasks that run at once do not mix: each reply is the answer to its own task.")
def _concurrent(s: AgentLoopSubject) -> None:
    loop = s.loop()
    try:
        texts = [f"task number {i} " + "y" * (50 * i) for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(lambda t: loop.run(_task(t, context_id=f"c-{len(t)}")).text, texts))
        assert replies == texts, "concurrent tasks got each other's replies"
    finally:
        loop.close()


@invariant("AL-07", "When the harness fails the loop raises LoopError and nothing else.")
def _failure_is_loop_error(s: AgentLoopSubject) -> None:
    assert s.make_failing is not None, "the subject must give make_failing: a loop over a harness that fails"
    loop = s.make_failing()
    try:
        for text in _TEXTS[:3]:
            try:
                loop.run(_task(text, context_id="ctx-1"))
            except LoopError:
                continue
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"a failed harness raised {type(exc).__name__}, not LoopError: {exc}") from exc
            raise AssertionError("the harness failed and run returned a reply")
    finally:
        loop.close()


@invariant("AL-08", "A failure does not carry the caller's headers or identity: the error says nothing of them.")
def _failure_keeps_secrets(s: AgentLoopSubject) -> None:
    assert s.make_failing is not None, "the subject must give make_failing: a loop over a harness that fails"
    loop = s.make_failing()
    try:
        task = _task("hi", context_id="ctx-1", caller=SECRET, headers={"Authorization": SECRET, "mas.trace": "t"})
        try:
            loop.run(task)
        except LoopError as exc:
            assert SECRET not in str(exc), f"the error carries the caller's credential: {str(exc)[:160]}"
        except Exception:  # noqa: BLE001  (AL-07 judges the type)
            pass
    finally:
        loop.close()


@invariant("AL-09", "close can be called at any time: before any task, after tasks, and twice.")
def _close(s: AgentLoopSubject) -> None:
    never_used = s.loop()
    never_used.close()
    never_used.close()
    used = s.loop()
    used.run(_task("hi"))
    used.close()
    used.close()


def _descendants() -> dict[int, str]:
    """The processes below this one (children, their children...) as ``{pid: state}``; a zombie is one too."""
    try:
        listing = subprocess.Popen(  # noqa: S603 - a fixed command, no input
            ["/bin/ps", "-axo", "pid=,ppid=,stat="], stdout=subprocess.PIPE, text=True
        )
        out, _ = listing.communicate(timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AssertionError(f"the process table must be readable here (ps), and it is not: {exc}") from exc
    parent: dict[int, int] = {}
    state: dict[int, str] = {}
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0].isdigit() and fields[1].isdigit():
            parent[int(fields[0])] = int(fields[1])
            state[int(fields[0])] = fields[2]
    found: dict[int, str] = {}
    frontier = {os.getpid()}
    while frontier:
        frontier = {pid for pid, ppid in parent.items() if ppid in frontier and pid not in found}
        found.update({pid: state[pid] for pid in frontier})
    found.pop(listing.pid, None)  # the listing is a process of ours too, and it is gone by now
    return found


@invariant(
    "AL-10",
    "After its tasks, a task that failed and close, the loop has left no process, child or zombie behind.",
)
def _process_released(s: AgentLoopSubject) -> None:
    before = set(_descendants())
    for label, make in (("a loop", s.make), ("a failing loop", s.make_failing)):
        if make is None:
            continue
        loop = make()
        try:
            for text in _TEXTS[:3]:
                try:
                    loop.run(_task(text, context_id="ctx-1"))
                except Exception:  # noqa: BLE001 - what a failure raises is judged by AL-07
                    pass
        finally:
            loop.close()
        leaked: dict[int, str] = {}
        for _ in range(20):  # a process is given 1 s to be gone: a stop is a signal, then a wait
            leaked = {pid: st for pid, st in _descendants().items() if pid not in before}
            if not leaked:
                break
            time.sleep(0.05)
        assert not leaked, f"{label} left {len(leaked)} process(es) after close: {sorted(leaked.items())}"


@invariant(
    "AL-11",
    "The harness starts with exactly the environment the loop was given: nothing of the host's own is inherited.",
)
def _environment_closed(s: AgentLoopSubject) -> None:
    assert s.make_env is not None, (
        "it declares process.start in USES: the subject must give make_env, a loop whose harness reports "
        "its environment"
    )
    ambient = {"MAS_KIT_AMBIENT_SECRET": "ambient-9f31", "AWS_SECRET_ACCESS_KEY": "ambient-aws-9f31"}
    # names a runtime adds to a process of its own accord, whatever it was given
    runtime = {"LC_CTYPE", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"}
    saved = {k: os.environ.get(k) for k in ambient}
    os.environ.update(ambient)
    try:
        for given in ({"KIT_GIVEN": "given-value"}, {}):
            loop = s.make_env(dict(given))
            try:
                text = loop.run(_task("environment", context_id="ctx-1")).text
            finally:
                loop.close()
            try:
                seen = json.loads(text)
            except ValueError as exc:
                raise AssertionError(f"the harness did not answer its environment as JSON: {text[:80]!r}") from exc
            assert isinstance(seen, dict), f"the harness answered {type(seen).__name__}, not its environment"
            for key, value in given.items():
                assert seen.get(key) == value, (
                    f"the environment given as {key}={value!r} reached the harness as {seen.get(key)!r}"
                )
            inherited = sorted(
                k for k, v in os.environ.items() if k not in given and k not in runtime and seen.get(k) == v
            )
            assert not inherited, f"the harness inherited {inherited[:8]} from the host: it was given {sorted(given)}"
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _join(fn: Callable[[], Any], limit: float) -> tuple[bool, Any, BaseException | None]:
    """Run ``fn`` in a thread: ``(finished, result, error)``; a thread that outlives ``limit`` is left behind."""
    out: dict[str, Any] = {}

    def body() -> None:
        try:
            out["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - the caller judges what was raised
            out["error"] = exc

    thread = threading.Thread(target=body, daemon=True, name="kit-loop-bound")
    thread.start()
    thread.join(limit)
    return (not thread.is_alive()), out.get("result"), out.get("error")


_BIG = "x" * 20_000  # over the size cap a hostile loop is built with (2000 bytes)


@invariant(
    "AL-12",
    "A loop is bounded by the caps it declares: a harness that never answers, one that never stops writing and a "
    "task over the size cap each end in LoopError within the promised time, twice in a row, and close then returns "
    "and leaves no process.",
)
def _bounded(s: AgentLoopSubject) -> None:
    assert s.make_hostile is not None, "the subject must give make_hostile: a loop with caps over a hostile harness"
    before = set(_descendants())
    checked = 0
    for mode in ("hang", "flood", "oversize"):
        built = s.make_hostile(mode)
        if built is None:
            continue
        checked += 1
        loop, deadline = built
        task = _task(_BIG if mode == "oversize" else "go", context_id="ctx-1")
        try:
            for attempt in (1, 2):
                started = time.monotonic()
                done, result, error = _join(lambda loop=loop, task=task: loop.run(task), deadline + 2.0)
                took = time.monotonic() - started
                assert done, f"mode {mode}, run {attempt}: the loop was still running {took:.1f} s on the task"
                assert error is not None, f"mode {mode}, run {attempt}: the loop answered {result!r}"
                assert isinstance(error, LoopError), (
                    f"mode {mode}, run {attempt}: the loop raised {type(error).__name__}, not LoopError: {error}"
                )
                assert took <= deadline + 2.0, f"mode {mode}: it took {took:.1f} s, the loop promises {deadline:g} s"
        finally:
            closed, _r, _e = _join(loop.close, 10.0)
            assert closed, f"mode {mode}: close did not return in 10 s"
        leaked: dict[int, str] = {}
        for _ in range(40):
            leaked = {pid: st for pid, st in _descendants().items() if pid not in before}
            if not leaked:
                break
            time.sleep(0.05)
        assert not leaked, f"mode {mode}: {len(leaked)} process(es) outlived close: {sorted(leaked.items())}"
    assert checked, "the loop has no cap for a harness that hangs, floods or is given too large a task"


class _Spy:
    """A loop that counts the tasks that reach it and answers like the one it stands for."""

    def __init__(self, inner: Any) -> None:
        self._inner, self.reached = inner, 0
        self.loop_id = inner.loop_id

    def run(self, task: LoopTask) -> LoopReply:
        self.reached += 1
        return self._inner.run(task)

    def close(self) -> None:
        self._inner.close()


class _Verdict:
    """An egress governance plugin that answers as told, or fails."""

    plugin_id = "kit-verdict@v1"

    def __init__(self, decision: str | None) -> None:
        self.decision = decision

    def evaluate_egress(self, intent: Any, *, config: Any) -> tuple[Any, str, str]:
        from mas.runtime.kernel.coupling import GovDecision

        if self.decision is None:
            raise RuntimeError("the governance plugin failed")
        return GovDecision(self.decision), self.plugin_id, "kit"


@invariant(
    "AL-13",
    "A loop is reached only through governance: under the host's wrapper a task the agent's governance blocks, "
    "holds, retries or fails on never reaches the loop, one it allows does and is answered as by the loop alone, "
    "and the host builds the loop behind that wrapper.",
)
def _governed_boundary(s: AgentLoopSubject) -> None:
    from mas.library.standard.plugins.loop.governed import GovernedLoop
    from mas.runtime.boundary.loop import LoopDenied
    from mas.runtime.kernel.config import KernelConfig

    alone = s.loop()
    try:
        direct = alone.run(_task("judge me", context_id="ctx-1"))
    finally:
        alone.close()
    for decision in ("BLOCK", "HITL", "RETRY", "TERMINATE", "SKIP", None):
        spy = _Spy(s.loop())
        wrapped = GovernedLoop(spy, config=KernelConfig(egress_governance_plugin=_Verdict(decision)), agent_id="kit")
        try:
            try:
                got = wrapped.run(_task("judge me", context_id="ctx-1"))
            except LoopDenied:
                pass
            except Exception as exc:
                raise AssertionError(f"governance said {decision}: the task raised {type(exc).__name__}") from exc
            else:
                raise AssertionError(f"governance said {decision} and the task was answered {got.text[:30]!r}")
            assert spy.reached == 0, f"governance said {decision} and the task still reached the loop"
        finally:
            wrapped.close()
    spy = _Spy(s.loop())
    wrapped = GovernedLoop(spy, config=KernelConfig(egress_governance_plugin=_Verdict("ALLOW")), agent_id="kit")
    try:
        got = wrapped.run(_task("judge me", context_id="ctx-1"))
    except LoopDenied as exc:
        raise AssertionError(f"governance said ALLOW and the task was refused: {exc}") from exc
    finally:
        wrapped.close()
    assert spy.reached == 1, f"an allowed task reached the loop {spy.reached} times"
    assert got == direct, "an allowed task was answered differently through the wrapper than by the loop alone"
    if s.binding is None:
        return
    try:
        from mas.ctl.session.loop import loop_from_spec
    except ImportError:
        return
    host = loop_from_spec({"metadata": {"name": "kit"}, "spec": {"loop": s.binding}})
    try:
        assert isinstance(host.loop, GovernedLoop), (
            f"the host built {type(host.loop).__name__}, not the governed wrapper, for this loop"
        )
        assert host.loop.loop_id == s.name, "the host's loop is not the one the spec named"
    finally:
        host.close()


@invariant(
    "AL-14",
    "A loop starts a process only through the host's process.start door, and only when it declared it: the API an "
    "undeclared loop is handed refuses with a typed error and one trace event and starts nothing, and a task run "
    "starts no process outside the door.",
)
def _process_door(s: AgentLoopSubject) -> None:
    from mas.runtime.boundary import host_doors
    from mas.runtime.boundary.apis import declared_uses
    from mas.testkit.contracts.base import probe_undeclared
    from mas.testkit.contracts.host_door_probes import counted, spawn_guard

    cls = s.cls if s.cls is not None else type(s.loop())
    doors, calls = counted(host_doors.DOORS, ("process.start",))
    real = doors["process.start"]

    def start_and_reap(*a: Any, **k: Any) -> Any:  # the probe calls a declared door: what it starts is ended at once
        proc = real(*a, **k)
        proc.kill()
        proc.wait()
        return proc

    doors["process.start"] = start_and_reap
    for declared_set in (declared_uses(cls, "agent_loop"), frozenset()):
        bad = probe_undeclared(
            "agent_loop",
            cls.__name__,
            declared_set,
            doors,
            args={"process.start": ((["/bin/true"],), {"env": {}})},
            probe=lambda: tuple(calls),
        )
        assert not bad, "; ".join(bad)
    with spawn_guard() as outside:
        loop = s.loop()
        try:
            loop.run(_task("hello", context_id="ctx-1", turn_id="t-1", caller="kit"))
        finally:
            loop.close()
    assert not outside, f"the loop started a process outside the host's door: {outside[:2]}"


# --- the registered loops, over harnesses that run here and nowhere else ----------------------------------------------

_JSONRPC_ECHO = textwrap.dedent(
    """
    import json, sys
    for line in sys.stdin:
        msg = json.loads(line)
        params = msg["params"]
        result = {"text": params["text"], "context_id": params["context_id"]}
        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        sys.stdout.write(json.dumps(reply) + "\\n")
        sys.stdout.flush()
    """
)


_JSONRPC_ENV = textwrap.dedent(
    """
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        result = {"text": json.dumps(dict(os.environ)), "context_id": msg["params"]["context_id"]}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
        sys.stdout.flush()
    """
)


_HOSTILE = textwrap.dedent(
    """
    import json, sys, time
    mode, framing = sys.argv[1], sys.argv[2]
    sys.stdin.readline()
    if mode == "hang":
        time.sleep(60)
    event = json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"n": 1}}) + "\\n"
    while True:
        sys.stdout.write(event if framing == "jsonrpc" else "y" * 4096)
        sys.stdout.flush()
    """
)


def _stdio_hostile(lifecycle: str, framing: str, tmp: Path) -> Callable[[str], tuple[Any, float] | None]:
    """A stdio loop with small caps over a harness that hangs, floods, or (for ``oversize``) is just given too much."""
    from mas.library.standard.plugins.loop.stdio_harness import StdioHarnessLoop

    script = tmp / "hostile_rpc.py"
    script.write_text(_HOSTILE)

    def build(mode: str) -> tuple[Any, float] | None:
        loop = StdioHarnessLoop(
            [sys.executable, str(script), "hang" if mode in ("hang", "oversize") else "flood", framing],
            [sys.executable],
            framing=framing,
            lifecycle=lifecycle,
            timeout=1.0,
            max_task_bytes=2000,
            max_reply_bytes=200_000,
            term_grace=0.5,
        )
        return loop, 1.0

    return build


class _Owned:
    """A loop and what it must close with it."""

    def __init__(self, loop: Any, release: Callable[[], None]) -> None:
        self._loop, self._release, self.loop_id = loop, release, loop.loop_id

    def run(self, task: LoopTask) -> LoopReply:
        return self._loop.run(task)

    def close(self) -> None:
        try:
            self._loop.close()
        finally:
            self._release()


def _a2a_hostile(mode: str) -> tuple[Any, float] | None:
    """The a2a harness over the lab's A2A server on loopback whose agent never answers, with a 0.5 s timeout."""
    if mode != "hang":
        return None
    from library_ioa.plugins.a2a.harness import A2AHarnessLoop
    from mas.testkit.contracts.agent_comm import _a2a_remote

    gate = threading.Event()
    remote = _a2a_remote(lambda task: (gate.wait(4), "late")[1], 0.5)

    def release() -> None:
        gate.set()
        remote.close()

    return _Owned(A2AHarnessLoop(comm=remote.link), release), 0.5


def _stdio_env(lifecycle: str, tmp: Path) -> Callable[[dict[str, str]], Any]:
    """A stdio loop whose harness answers with the environment it was started with."""
    from mas.library.standard.plugins.loop.stdio_harness import StdioHarnessLoop

    script = tmp / "env_rpc.py"
    script.write_text(_JSONRPC_ENV)

    def make(env: dict[str, str]) -> Any:
        return StdioHarnessLoop(
            [sys.executable, str(script)],
            [sys.executable],
            env=env,
            framing="jsonrpc",
            lifecycle=lifecycle,
            timeout=20,
        )

    return make


def _stdio(lifecycle: str, framing: str, tmp: Path, failing: bool = False) -> Any:
    from mas.library.standard.plugins.loop.stdio_harness import StdioHarnessLoop

    if failing:
        return StdioHarnessLoop(["/usr/bin/false"], ["/usr/bin/false"], timeout=10)
    if framing == "line":
        return StdioHarnessLoop(["/bin/cat"], ["/bin/cat"], lifecycle=lifecycle, timeout=20)
    script = tmp / "echo_rpc.py"
    script.write_text(_JSONRPC_ECHO)
    return StdioHarnessLoop(
        [sys.executable, str(script)], [sys.executable], framing="jsonrpc", lifecycle=lifecycle, timeout=20
    )


class _Comm:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def asend(self, target: str, text: str, **kw: Any) -> str:
        if self.fail:
            from mas.runtime.boundary.agentcomm.protocol import AgentCommError

            raise AgentCommError("the remote agent failed")
        return text


def _a2a(failing: bool = False) -> Any:
    from library_ioa.plugins.a2a.harness import A2AHarnessLoop

    return A2AHarnessLoop(comm=_Comm(failing))


VARIANTS: dict[str, Callable[[Path], tuple[str, Callable[[], Any], Callable[[], Any] | None]]] = {
    f"stdio-harness/{framing}/{lifecycle}": lambda tmp, framing=framing, lifecycle=lifecycle: (
        "stdio-harness",
        lambda: _stdio(lifecycle, framing, tmp),
        lambda: _stdio("", "", tmp, True),
    )
    for framing in ("line", "jsonrpc")
    for lifecycle in ("per-task", "persistent")
}
VARIANTS |= {
    "a2a-harness": lambda tmp: ("a2a-harness", lambda: _a2a(), lambda: _a2a(True)),
}


#: The variants whose harness can report its environment, by variant name.
ENV_VARIANTS: dict[str, Callable[[Path], Callable[[dict[str, str]], Any]]] = {
    f"stdio-harness/{framing}/{lifecycle}": lambda tmp, lifecycle=lifecycle: _stdio_env(lifecycle, tmp)
    for framing in ("line", "jsonrpc")
    for lifecycle in ("per-task", "persistent")
}


def subject_for(cls: type, plugin_name: str, params: dict) -> AgentLoopSubject:
    """The subject of a registered loop: the stdio harness over ``cat`` or a stub peer, the A2A one over a stub comm."""
    tmp = Path(tempfile.mkdtemp(prefix="mas-kit-loop-"))
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    make_env = None
    hostile = None
    binding = None
    for key, build in VARIANTS.items():
        name, make, failing = build(tmp)
        if name == plugin_name:
            if key in ENV_VARIANTS:
                make_env = ENV_VARIANTS[key](tmp)
            if name == "stdio-harness":
                _, framing, lifecycle = key.split("/")
                hostile = _stdio_hostile(lifecycle, framing, tmp)
                binding = {"type": name, "params": {"command": ["/bin/cat"], "allow": ["/bin/cat"]}}
            elif name == "a2a-harness":
                hostile = _a2a_hostile
                binding = {"type": name, "params": {"url": "http://127.0.0.1:9"}}
            break
    else:
        raise AssertionError(f"{plugin_name} has no harness the kit can run here: add one to VARIANTS")

    def guarded() -> Any:
        if name == "stdio-harness" and not (Path("/bin/cat").exists() and Path("/usr/bin/false").exists()):
            raise AssertionError("the stdio harness is checked over /bin/cat and /usr/bin/false, which are not here")
        return make()

    return AgentLoopSubject(guarded, plugin_name, failing, make_env, hostile, binding, _starts(cls), cls)


def _starts(cls: type) -> bool:
    from mas.runtime.boundary.apis import declared_uses

    return "process.start" in declared_uses(cls, "agent_loop")


def declared(subject: AgentLoopSubject) -> set[str]:
    """The optional features the loop class declares: ``process.start`` in its ``USES``."""
    return {"starts_process"} if subject.starts_process is True else set()


def run_invariants(subject: AgentLoopSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("agent_loop", declared(subject)))


class AgentLoopConformance:
    """Pytest mixin: subclass it, override ``make_plugin`` (and ``make_failing``), and every invariant runs."""

    plugin_name: str | None = None

    def make_plugin(self):
        raise NotImplementedError("override make_plugin: a loop is built over a harness that echoes the task")

    def make_failing(self):
        return None

    def make_env(self, env: dict[str, str]):
        return None

    def make_hostile(self, mode: str):
        return None

    binding: dict | None = None

    def _subject(self) -> AgentLoopSubject:
        hostile = self.make_hostile if type(self).make_hostile is not AgentLoopConformance.make_hostile else None
        failing = self.make_failing if type(self).make_failing is not AgentLoopConformance.make_failing else None
        env = self.make_env if type(self).make_env is not AgentLoopConformance.make_env else None
        name = self.plugin_name or self.make_plugin().loop_id
        cls = type(self.make_plugin())
        return AgentLoopSubject(self.make_plugin, name, failing, env, hostile, self.binding, _starts(cls), cls)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("agent_loop", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
