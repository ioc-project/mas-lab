#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The executor conformance kit.

An executor runs a run exactly once: ``attempt(do_run, before_attempt=...)`` calls ``do_run(deadline)`` (the host's
runner, in a thread) and reports an ``AttemptResult``. It never retries (a retrier decides that) and owns no cache or
``result.json`` (the host does). What the rest of the lab relies on: one attempt is one call of the runner, whatever
happens; the executor reports a failure as a result, with a reason, instead of raising; state that could not be
prepared stops the attempt before the runner starts and is final; an attempt that hangs is given up on in bounded
time; a cancelled attempt is cancelled; and one executor may serve many attempts at once without mixing them up.

Run it from the command line, ``mas-ctl verify --plugin executor native``, or in pytest::

    class TestMyExecutor(ExecutorConformance):
        plugin_class = MyExecutor
"""

from __future__ import annotations

import asyncio
import copy
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import AttemptResult
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class ExecutorSubject:
    make: Callable[[], Any]
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    """Params the executor is configured with (``validate_params`` is called with them, as the host does)."""

    def executor(self, timeout_s: float | None = None) -> Any:
        p = self.make()
        p.validate_params(dict(self.params))
        if timeout_s is not None and "timeout" in declared(self):
            p.timeout_s = timeout_s
        return p


def declared(s: ExecutorSubject) -> set[str]:
    """The optional features the executor class declares: a ``timeout_s`` attribute, the bound the host sets."""
    return {"timeout"} if hasattr(getattr(s.make, "__wrapped__", s.make), "timeout_s") else set()


def _attempt(
    ex: Any, do_run: Callable[[float], dict], before: Callable[[], Any] | None = None, guard: float = 20.0
) -> AttemptResult:
    async def go() -> AttemptResult:
        coro = ex.attempt(do_run) if before is None else ex.attempt(do_run, before_attempt=before)
        return await asyncio.wait_for(coro, timeout=guard)

    return asyncio.run(go())


def _ok(content: str = "answer") -> Callable[[float], dict]:
    return lambda deadline: {"status": "ok", "content": content}


class Calls:
    """A runner that counts how it was called."""

    def __init__(self, behave: Callable[[float], dict]) -> None:
        self.behave, self.deadlines, self.lock = behave, [], threading.Lock()

    def __call__(self, deadline: float) -> dict:
        with self.lock:
            self.deadlines.append(deadline)
        return self.behave(deadline)


def _boom(exc: BaseException) -> Callable[[float], dict]:
    def run(deadline: float) -> dict:
        raise exc

    return run


_RUNNERS: list[tuple[str, Callable[[float], dict]]] = [
    ("ok", _ok()),
    ("ok, no content", lambda d: {"status": "ok"}),
    ("empty dict", lambda d: {}),
    ("content is None", lambda d: {"status": "ok", "content": None}),
    ("content is a number", lambda d: {"status": "ok", "content": 5}),
    ("error status with text", lambda d: {"status": "error", "content": "model refused"}),
    ("error status, no text", lambda d: {"status": "error"}),
    ("error status, empty text", lambda d: {"status": "error", "content": ""}),
    ("raises RuntimeError with text", _boom(RuntimeError("boom"))),
    ("raises RuntimeError with no text", _boom(RuntimeError())),
    ("raises ValueError", _boom(ValueError("bad"))),
    ("raises KeyError", _boom(KeyError("k"))),
    ("raises OSError", _boom(OSError("disk"))),
    ("raises an assertion with no text", _boom(AssertionError())),
]


@invariant(
    "EX-01",
    "One attempt is one call of the runner, with a deadline in the future (none when the executor has no time limit), "
    "whether it succeeds or fails.",
)
def _once(s: ExecutorSubject) -> None:
    for label, behave in _RUNNERS:
        ex = s.executor()
        runner = Calls(behave)
        before = time.monotonic()
        _attempt(ex, runner)
        assert len(runner.deadlines) == 1, (
            f"{label}: the runner was called {len(runner.deadlines)} times in one attempt"
        )
        deadline = runner.deadlines[0]
        limit = getattr(ex, "timeout_s", None)
        if limit is None and deadline is None:
            continue  # no time limit: no deadline
        assert isinstance(deadline, float), f"{label}: the deadline is a {type(deadline).__name__}, not a float"
        assert deadline > before, f"{label}: the deadline is already past"
        if limit is not None:
            assert deadline <= time.monotonic() + float(limit) + 1.0, (
                f"{label}: the deadline is further away than timeout_s={limit}"
            )


@invariant(
    "EX-02", "A failing run is a result, not an exception: whatever the runner does, attempt returns an AttemptResult."
)
def _total(s: ExecutorSubject) -> None:
    for label, behave in _RUNNERS:
        try:
            got = _attempt(s.executor(), behave)
        except BaseException as exc:
            raise AssertionError(f"{label}: attempt raised {type(exc).__name__}: {exc}") from exc
        assert isinstance(got, AttemptResult), f"{label}: returned a {type(got).__name__}"
        assert isinstance(got.status, str) and isinstance(got.error, str) and isinstance(got.output, str), (
            f"{label}: status, error and output must be text"
        )
        assert isinstance(got.fatal, bool), f"{label}: fatal is {got.fatal!r}"


@invariant(
    "EX-03",
    "A failed run says so and says why: status error with a non-empty reason; a run that finished is not an error.",
)
def _truthful(s: ExecutorSubject) -> None:
    failing = [x for x in _RUNNERS if x[0].startswith(("error", "raises"))]
    for label, behave in failing:
        got = _attempt(s.executor(), behave)
        assert got.status == "error", f"{label}: status is {got.status!r}, not 'error'"
        assert got.error.strip(), f"{label}: an error with no reason"
    for label, behave in [x for x in _RUNNERS if x[0].startswith("ok")]:
        got = _attempt(s.executor(), behave)
        assert got.status != "error", f"{label}: a run that finished is reported as {got.status!r}: {got.error}"
        assert not got.error, f"{label}: a run that finished carries the error {got.error!r}"


@invariant("EX-04", "What the runner returned comes back as it was, and is not changed.")
def _result_kept(s: ExecutorSubject) -> None:
    sent = {"status": "ok", "content": "é日本", "nested": {"k": [1, None, {"x": 2.5}]}, "n": 3}
    made: dict = {}

    def run(deadline: float) -> dict:
        made.update(copy.deepcopy(sent))
        return made

    got = _attempt(s.executor(), run)
    assert made == sent, "the executor changed the runner's result"
    assert got.result == sent, f"the result that came back is not the runner's: {got.result}"
    assert got.output == "é日本" or got.output == str(sent) or got.output, "the output is empty for a run with content"


@invariant(
    "EX-05",
    "Preparation comes first and its failure is final: a failing before_attempt means the runner never starts and the failure is fatal, with a reason.",  # noqa: E501
)
def _before(s: ExecutorSubject) -> None:
    order: list[str] = []

    async def prepare() -> None:
        order.append("prepare")

    runner = Calls(lambda d: order.append("run") or {"status": "ok", "content": "x"})
    got = _attempt(s.executor(), runner, prepare)
    assert order == ["prepare", "run"], f"the order of events was {order}"
    assert got.status != "error", f"prepared state, finished run, status {got.status!r}"

    for exc in (RuntimeError("no workspace"), OSError("disk full"), ValueError("bad")):

        async def broken(exc: Exception = exc) -> None:
            raise exc

        runner = Calls(_ok())
        got = _attempt(s.executor(), runner, broken)
        assert not runner.deadlines, f"the runner started although preparing raised {type(exc).__name__}"
        assert got.status == "error" and got.fatal, (
            f"preparing raised {type(exc).__name__}: status {got.status!r}, fatal {got.fatal}"
        )
        assert got.error.strip(), f"preparing raised {type(exc).__name__} and the result has no reason"


def _shrunk_grace(ex: Any) -> tuple[Any, float | None]:
    mod = sys.modules.get(type(ex).__module__)
    old = getattr(mod, "RUNNER_GRACE_S", None) if mod else None
    if mod is not None and old is not None:
        mod.RUNNER_GRACE_S = 0.1
    return mod, old


@invariant(
    "EX-06",
    "A runner that hangs past the timeout is given up on in bounded time, and the attempt is an error that says so.",
)
def _timeout(s: ExecutorSubject) -> None:
    ex = s.executor(timeout_s=0.3)
    mod, old = _shrunk_grace(ex)
    release = threading.Event()
    guard = 3.0 if old is not None else 9.0  # an executor with its own grace period is given time for it

    async def go() -> tuple[AttemptResult, float]:
        started = time.monotonic()
        try:
            got = await asyncio.wait_for(
                ex.attempt(lambda d: {"status": "ok", "content": "late"} if release.wait(30) else {}), guard
            )
        finally:
            release.set()  # before the loop closes, which waits for its threads
        return got, time.monotonic() - started

    try:
        got, elapsed = asyncio.run(go())
    except (TimeoutError, asyncio.TimeoutError):
        raise AssertionError(
            f"a runner that hangs held the attempt for more than {guard:g}s with timeout_s=0.3"
        ) from None
    finally:
        if mod is not None and old is not None:
            mod.RUNNER_GRACE_S = old
    assert got.status == "error" and got.error.strip(), f"a hung runner gave status {got.status!r}, error {got.error!r}"
    assert elapsed < guard - 0.5, f"a hung runner was given up on after {elapsed:.1f}s with timeout_s=0.3"


@invariant(
    "EX-07", "A cancelled attempt is cancelled: the cancellation reaches the caller instead of becoming a result."
)
def _cancel(s: ExecutorSubject) -> None:
    release = threading.Event()

    async def go() -> str:
        started = threading.Event()

        def run(deadline: float) -> dict:
            started.set()
            release.wait(10)
            return {"status": "ok", "content": "x"}

        task = asyncio.ensure_future(s.executor().attempt(run))
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=3.0)
        except asyncio.CancelledError:
            return "cancelled"
        except (TimeoutError, asyncio.TimeoutError):
            return "hung"
        finally:
            release.set()  # before the loop closes, which waits for its threads
        return "answered"

    try:
        verdict = asyncio.run(go())
    finally:
        release.set()
    assert verdict == "cancelled", f"a cancelled attempt {verdict} instead of being cancelled"


@invariant(
    "EX-08",
    "One executor serves many attempts: after a failure it runs the next as a new one would, and attempts at once are not mixed up.",  # noqa: E501
)
def _shared(s: ExecutorSubject) -> None:
    ex = s.executor()
    _attempt(ex, _boom(RuntimeError("first fails")))
    after = _attempt(ex, _ok("second"))
    fresh = _attempt(s.executor(), _ok("second"))
    assert (after.status, after.error, after.fatal, after.output) == (
        fresh.status,
        fresh.error,
        fresh.fatal,
        fresh.output,
    ), "a failed attempt changed how the next one ran"

    async def many() -> list[AttemptResult]:
        def make(i: int) -> Callable[[float], dict]:
            def run(deadline: float) -> dict:
                time.sleep(0.02 * (5 - i))
                if i % 2:
                    raise RuntimeError(f"fail-{i}")
                return {"status": "ok", "content": f"out-{i}"}

            return run

        return list(await asyncio.gather(*(ex.attempt(make(i)) for i in range(5))))

    got = asyncio.run(many())
    for i, r in enumerate(got):
        if i % 2:
            assert r.status == "error" and f"fail-{i}" in r.error, f"attempt {i} got {r.status!r}/{r.error!r}"
        else:
            assert r.status != "error" and r.output == f"out-{i}", f"attempt {i} got {r.status!r}/{r.output!r}"


@invariant(
    "EX-09", "is_complete is a pure yes or no: an error is never complete, and the result it is shown is not changed."
)
def _complete(s: ExecutorSubject) -> None:
    ex = s.executor()
    for result in ({}, {"status": "ok", "content": "x"}, {"status": "error", "content": "e"}, {"content": None}):
        for status in ("ok", "cached", "error", "", "weird"):
            for error in ("", "boom", "é"):
                before = copy.deepcopy(result)
                try:
                    a = ex.is_complete(result, status=status, error=error)
                    b = s.executor().is_complete(result, status=status, error=error)
                except Exception as exc:
                    raise AssertionError(
                        f"is_complete({result}, status={status!r}) raised {type(exc).__name__}: {exc}"
                    ) from exc
                assert isinstance(a, bool), f"is_complete returned {a!r}, not a bool"
                assert a == b, f"is_complete({result}, status={status!r}, error={error!r}) differs between instances"
                assert result == before, "is_complete changed the result"
                if status == "error":
                    assert not a, f"a run with status error is called complete (error={error!r})"


@invariant("EX-10", "Params it does not take are refused with a ValueError when it is configured, not ignored.")
def _params(s: ExecutorSubject) -> None:
    p = s.make()
    for bad in ({"__unknown__": 1}, {"timeout": 1, "__unknown__": None}):
        try:
            p.validate_params({**s.params, **bad})
        except ValueError:
            continue
        except Exception as exc:
            raise AssertionError(f"{bad} raised {type(exc).__name__}, not ValueError") from exc
        raise AssertionError(f"{bad} was accepted")


_HIDDEN = [
    "LLM request failed: 503 upstream",
    "partial answer. LLM request failed: timeout. more text",
    "[send] agent 'writer' via a2a failed: connection refused",
    "[send] agent 'writer' failed: boom",
    "a: fine\n[send] agent 'writer' not available on bus\nb: fine",
]
_NOT_HIDDEN = [
    "the answer is 42",
    "an LLM can fail; the request did not",
    "[send] agent 'writer' failed: llm_cache miss for key abc",
]


def _completed(ex: Any, got: AttemptResult) -> bool:
    """What the host does with an attempt: it counts only if it is not an error and the executor calls it complete."""
    return got.status != "error" and bool(ex.is_complete(got.result, status=got.status, error=got.error))


@invariant(
    "EX-11",
    "A failure hidden in the run's own text (a failed model call, a failed send to a peer, a missing peer) is not reported as a complete run; a run whose text merely mentions failing, or whose peer failed only on a replay cache miss, still is.",  # noqa: E501
)
def _hidden(s: ExecutorSubject) -> None:
    for text in _HIDDEN:
        ex = s.executor()
        got = _attempt(ex, lambda d, t=text: {"status": "ok", "content": t})
        assert not _completed(ex, got), f"a run ending in {text!r} is reported complete (status {got.status!r})"
    for text in _NOT_HIDDEN:
        ex = s.executor()
        got = _attempt(ex, lambda d, t=text: {"status": "ok", "content": t})
        assert _completed(ex, got), f"a good run ending in {text!r} is reported incomplete ({got.status}: {got.error})"


@invariant(
    "EX-12",
    "A runner that returns something that is not a result mapping (nothing, text, a list) is a failed run with a reason, not an exception and not a success.",  # noqa: E501
)
def _runner_contract(s: ExecutorSubject) -> None:
    for label, value in (("None", None), ("a string", "done"), ("a list", [1, 2]), ("a number", 7)):
        ex = s.executor()
        try:
            got = _attempt(ex, lambda d, v=value: v)  # type: ignore[arg-type,return-value]
        except BaseException as exc:
            raise AssertionError(f"a runner returning {label}: attempt raised {type(exc).__name__}: {exc}") from exc
        assert isinstance(got, AttemptResult), f"a runner returning {label}: got a {type(got).__name__}"
        assert got.status == "error" and got.error.strip(), (
            f"a runner returning {label} gave status {got.status!r}, error {got.error!r}"
        )


def run_invariants(subject: ExecutorSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("executor", declared(subject)))


class ExecutorConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}

    def _subject(self) -> ExecutorSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return ExecutorSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("executor", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
