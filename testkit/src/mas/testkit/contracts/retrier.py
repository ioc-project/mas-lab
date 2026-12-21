#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The retrier conformance kit.

A retrier decides, from the attempts a run has had, whether it runs again and after how long: ``decide(history)``
returns a ``RetryDecision(retry, delay_s, reason)``. It is pure (the same history gives the same decision), because a
CI job that re-runs a failed experiment rebuilds the history from ``result.json`` and must reach the decision the
first process would have reached. It must end: an experiment whose runs keep failing stops retrying. It never retries
a run that completed, nor a failure the executor marked fatal, and the wait it asks for is a finite, bounded number
of seconds even when the error text carries a hostile hint.

Run it from the command line, ``mas-ctl verify --plugin retrier native``, or in pytest::

    class TestMyRetrier(RetrierConformance):
        plugin_class = MyRetrier
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mas.lab.benchmark.execution.roles import MAX_SPENT_ATTEMPTS, AttemptRecord, RetryDecision
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

MAX_DELAY_S = 24 * 3600.0
"""The longest wait a decision may ask for: a day. A hint from an endpoint is not trusted past this."""

TRANSIENT = "connection reset by peer"


@dataclass
class RetrierSubject:
    make: Callable[[], Any]
    name: str
    params: dict[str, Any] = field(default_factory=dict)
    """Params the retrier is configured with (``validate_params`` is called with them, as the host does)."""

    def retrier(self, params: dict[str, Any] | None = None) -> Any:
        p = self.make()
        p.validate_params(dict(self.params if params is None else params))
        return p


def _histories() -> list[tuple[str, list[AttemptRecord]]]:
    err = AttemptRecord("error", TRANSIENT)
    ok = AttemptRecord("ok")
    texts = [
        "",
        "timeout",
        "HTTP 429 retry-after: 2",
        "retry-after: 0.5",
        "retry-after-ms: 1500",
        "Retry-After: 99999999999999999999999999",
        "retry-after-ms: 99999999999999999999999999999999",
        "retry-after: 00000000000000000000000000000000000000000000.5",
        "http 401 unauthorized",
        "TLS certificate verification failed",
        "malformed spec",
        "gateway refused",
        "é日本 \x00 \n\t" + "x" * 5000,
    ]
    out: list[tuple[str, list[AttemptRecord]]] = [("no attempt", [])]
    out += [(f"{n} transient failure(s)", [err] * n) for n in (1, 2, 3, 4, 7, 12)]
    out += [(f"error text {t[:30]!r}", [AttemptRecord("error", t)]) for t in texts]
    out += [(f"three errors ending in {t[:30]!r}", [err, err, AttemptRecord("error", t)]) for t in texts]
    out += [
        ("a success", [ok]),
        ("an error then a success", [err, ok]),
        ("a cached result", [AttemptRecord("cached")]),
        ("an unknown status", [AttemptRecord("weird", "x")]),
        ("a fatal error", [AttemptRecord("error", TRANSIENT, True)]),
        ("a fatal error after errors", [err, err, AttemptRecord("error", TRANSIENT, True)]),
        ("the host's cap on spent attempts", [err] * MAX_SPENT_ATTEMPTS),
        ("past the host's cap", [err] * (MAX_SPENT_ATTEMPTS + 50)),
        ("earlier rounds", [AttemptRecord("error", "earlier round")] * 3),
    ]
    return out


def _check_shape(d: Any, label: str) -> None:
    assert isinstance(d, RetryDecision), f"{label}: returned a {type(d).__name__}, not a RetryDecision"
    assert isinstance(d.retry, bool), f"{label}: retry is {d.retry!r}, not a bool"
    assert isinstance(d.delay_s, (int, float)) and not isinstance(d.delay_s, bool), (
        f"{label}: delay_s is {d.delay_s!r}, not a number"
    )
    assert isinstance(d.reason, str), f"{label}: reason is {d.reason!r}, not text"


def _decide(s: RetrierSubject, history: list[AttemptRecord], label: str) -> RetryDecision:
    try:
        d = s.retrier().decide(list(history))
    except Exception as exc:
        raise AssertionError(f"{label}: raised {type(exc).__name__}: {exc}") from exc
    _check_shape(d, label)
    return d


@invariant("RT-01", "Every history gets a decision: a bool, a number of seconds and a reason, never an exception.")
def _total(s: RetrierSubject) -> None:
    for label, history in _histories():
        _decide(s, history, label)


@invariant("RT-02", "The wait it asks for is finite, never negative and at most a day, whatever the error text hints.")
def _bounded_delay(s: RetrierSubject) -> None:
    for label, history in _histories():
        d = _decide(s, history, label)
        assert math.isfinite(d.delay_s), f"{label}: delay_s is {d.delay_s}"
        assert d.delay_s >= 0, f"{label}: delay_s is {d.delay_s}"
        assert d.delay_s <= MAX_DELAY_S, f"{label}: it asks to wait {d.delay_s:g}s, more than a day"
        if not d.retry:
            assert d.delay_s == 0, f"{label}: no retry but a wait of {d.delay_s}s"


@invariant(
    "RT-03",
    "The same history gives the same decision, from one instance called twice and from two; the history is left as it was.",  # noqa: E501
)
def _pure(s: RetrierSubject) -> None:
    used = s.retrier()
    for label, history in _histories():
        given = list(history)
        a = used.decide(given)
        b = used.decide(list(history))
        c = s.retrier().decide(list(history))
        assert given == history, f"{label}: the history it was given was changed"
        assert a == b, f"{label}: one instance decided {a} then {b} for one history"
        assert a == c, f"{label}: two instances decided {a} and {c} for one history"


@invariant("RT-04", "What it decided before does not change what it decides: a used instance decides like a new one.")
def _stateless(s: RetrierSubject) -> None:
    cases = _histories()
    used = s.retrier()
    for _, history in cases:
        used.decide(list(history))
    for label, history in cases:
        want = s.retrier().decide(list(history))
        assert used.decide(list(history)) == want, (
            f"{label}: an instance that decided other histories first decided differently"
        )


@invariant("RT-05", "A run that completed is never run again.")
def _no_retry_after_success(s: RetrierSubject) -> None:
    err = AttemptRecord("error", TRANSIENT)
    for last in (AttemptRecord("ok"), AttemptRecord("cached"), AttemptRecord("done", "no error")):
        for n in (0, 1, 2, 5):
            history = [err] * n + [last]
            d = _decide(s, history, f"{n} error(s) then {last.status!r}")
            assert not d.retry, f"{n} error(s) then {last.status!r}: it asked for a retry of a run that completed"


@invariant(
    "RT-06",
    "A failure the executor marked fatal is never retried, whatever its text and however few attempts were spent.",
)
def _no_retry_fatal(s: RetrierSubject) -> None:
    for text in ("", TRANSIENT, "timeout", "retry-after: 1", "gateway refused", "é"):
        for n in (0, 1, 2, 5):
            history = [AttemptRecord("error", TRANSIENT)] * n + [AttemptRecord("error", text, True)]
            d = _decide(s, history, f"fatal {text!r} after {n}")
            assert not d.retry, f"fatal {text!r} after {n} attempt(s): it asked for a retry"


@invariant(
    "RT-07",
    "A run that keeps failing stops being retried, and a stop is final: more failures never bring a retry back.",
)
def _terminates(s: RetrierSubject) -> None:
    for text in (TRANSIENT, "timeout", "", "earlier round", "retry-after: 1", "gateway refused"):
        history: list[AttemptRecord] = []
        stopped_at = None
        for n in range(1, MAX_SPENT_ATTEMPTS + 60):
            history.append(AttemptRecord("error", text))
            d = s.retrier().decide(list(history))
            if not d.retry:
                stopped_at = stopped_at or n
            elif stopped_at is not None:
                raise AssertionError(
                    f"error {text!r}: it stopped after {stopped_at} attempt(s) and asked for a retry again after {n}"
                )
        assert stopped_at is not None, f"error {text!r}: still retrying after {len(history)} failed attempts"
        assert stopped_at <= MAX_SPENT_ATTEMPTS, (
            f"error {text!r}: it stopped after {stopped_at} attempts, past the {MAX_SPENT_ATTEMPTS} the host keeps"
        )


def _params_of(s: RetrierSubject) -> frozenset[str]:
    """The settings the retrier class declares (``PARAMS``): read from the class, not found by trying them."""
    return frozenset(getattr(getattr(s.make, "__wrapped__", s.make), "PARAMS", ()))


def declared(s: RetrierSubject) -> set[str]:
    """The optional features the retrier class declares."""
    params = _params_of(s)
    out = set()
    if "max_attempts" in params:
        out.add("max_attempts")
    if params & {"max_attempts", "backoff_s"}:
        out.add("numeric_params")
    return out


@invariant(
    "RT-08",
    "An attempt cap it accepts is kept: with max_attempts=k the k-th failure is not retried, the first try counted.",
)
def _cap(s: RetrierSubject) -> None:
    for k in (1, 2, 3, 5):
        p = s.retrier({**s.params, "max_attempts": k})
        for n in range(1, k + 3):
            d = p.decide([AttemptRecord("error", TRANSIENT)] * n)
            if n >= k:
                assert not d.retry, f"max_attempts={k}: failure number {n} was retried"


@invariant(
    "RT-09",
    "Params it does not take are refused with a ValueError, and a refused params leaves it configured as before.",
)
def _params(s: RetrierSubject) -> None:
    p = s.retrier()
    history = [[AttemptRecord("error", TRANSIENT)] * n for n in (1, 2, 3, 6)]
    before = [p.decide(list(h)) for h in history]
    for bad in ({"__unknown__": 1}, {"max_attempts": 2, "__unknown__": 1}, {"backoff_s": 0.1, "__unknown__": None}):
        try:
            p.validate_params(bad)
        except ValueError:
            pass
        except Exception as exc:
            raise AssertionError(f"{bad} raised {type(exc).__name__}, not ValueError") from exc
        else:
            raise AssertionError(f"{bad} was accepted")
        after = [p.decide(list(h)) for h in history]
        assert after == before, f"{bad} was refused but changed how it decides"


@invariant(
    "RT-10",
    "A count or a wait it takes as a param must be a real, sensible number: zero attempts, a negative or non-finite wait and a boolean are refused.",  # noqa: E501
)
def _numeric_params(s: RetrierSubject) -> None:
    probes = {
        "max_attempts": (0, -1, True, 1.5, "3", None, float("nan"), float("inf")),
        "backoff_s": (-1, -0.001, True, "1", None, float("nan"), float("inf"), -float("inf")),
    }
    for name in sorted(_params_of(s) & probes.keys()):
        values = probes[name]
        s.make().validate_params({name: 2 if name == "max_attempts" else 1.0})  # declared: a sensible value is taken
        for v in values:
            try:
                s.make().validate_params({name: v})
            except ValueError:
                continue
            except Exception as exc:
                raise AssertionError(f"{name}={v!r} raised {type(exc).__name__}, not ValueError") from exc
            raise AssertionError(f"{name}={v!r} was accepted")


_TRANSIENT_TEXTS = (
    "connection reset by peer",
    "run timed out after 300s (executor.timeout)",
    "HTTP 503 service unavailable",
    "HTTP 429 too many requests",
    "HTTP 500 internal error",
    "",
)
_FINAL_TEXTS = (
    "HTTP 401 unauthorized",
    "http 403 forbidden",
    "TLS certificate verification failed: self signed certificate",
    "authentication/authorization failed for the endpoint",
    "malformed spec: agents.0 has no id",
)


@invariant(
    "RT-11",
    "A transient failure (a reset, a timeout, or a 429 or 5xx) is retried while attempts remain; a failure no retry can repair (401/403, a TLS failure, an authentication error, a malformed spec) is not.",  # noqa: E501
)
def _classification(s: RetrierSubject) -> None:
    params = _params_of(s)
    roomy = {**s.params, **{k: v for k, v in (("max_attempts", 5), ("backoff_s", 0.0)) if k in params}}
    p = s.retrier(roomy)
    first_retried = 0
    for text in _TRANSIENT_TEXTS:
        d = p.decide([AttemptRecord("error", text)])
        first_retried += bool(d.retry)
        assert d.retry or not first_retried, f"after retrying other transient failures, {text!r} was not retried"
    assert first_retried, "no transient failure is ever retried, so no run survives a hiccup"
    for text in _FINAL_TEXTS:
        for n in (1, 2):
            d = p.decide([AttemptRecord("error", text)] * n)
            assert not d.retry, f"failure number {n} with the final error {text!r} was retried"


def run_invariants(subject: RetrierSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("retrier", declared(subject)))


class RetrierConformance:
    """Pytest mixin: subclass it, set ``plugin_class`` (and ``params`` if it needs some), and every invariant runs."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    params: dict[str, Any] = {}

    def _subject(self) -> RetrierSubject:
        assert self.plugin_class is not None, "set plugin_class"
        return RetrierSubject(self.plugin_class, self.plugin_name or self.plugin_class.__name__, dict(self.params))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("retrier", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
