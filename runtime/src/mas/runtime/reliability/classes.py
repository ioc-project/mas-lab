#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Typed failure classes for LLM and tool calls.

Infra retry, the circuit breaker, and ingress governance all key off this
enum — not off exception-string matching.
"""

from __future__ import annotations

from enum import Enum


class FailureClass(str, Enum):
    """What kind of failure happened, independent of the transport.

    ``transient``
        The peer answered or the socket dropped mid-flight. A second
        identical call may succeed (HTTP 429/5xx, timeout, reset).
    ``unavailable``
        The peer is not there (connect refused, DNS, missing tool,
        open circuit). Retry a few times, then open the breaker.
    ``application``
        The call ran and returned a domain error (4xx business body,
        tool raised ValueError). Store in working memory; do not retry
        the same arguments unless a governance plugin says so.
    ``fatal``
        Will not heal without a config change (TLS verify, 401/403).
        Never retry.
    """

    TRANSIENT = "transient"
    UNAVAILABLE = "unavailable"
    APPLICATION = "application"
    FATAL = "fatal"


class ClassifiedFailure(RuntimeError):
    """Exception that already knows its :class:`FailureClass`."""

    #: Whether the request left the caller before it failed. A failure that says ``False`` (a refused connection, an
    #: open circuit) ran nothing at the peer, so even a call that must not run twice may go to another route.
    sent: bool = True

    def __init__(
        self,
        message: str,
        *,
        failure_class: FailureClass,
        code: str = "",
        attempts: int = 0,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_class = failure_class
        self.code = code or failure_class.value
        self.attempts = attempts
        # Server-provided wait before the next try (Retry-After), in seconds.
        self.retry_after_s = retry_after_s

    def with_attempts(self, attempts: int) -> ClassifiedFailure:
        again = ClassifiedFailure(
            str(self),
            failure_class=self.failure_class,
            code=self.code,
            attempts=attempts,
            retry_after_s=self.retry_after_s,
        )
        again.sent = self.sent
        return again


def failure_class_of(error: BaseException | None) -> str:
    """The :class:`FailureClass` value an exception (or the one that caused it) carries, or ``""``."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, ClassifiedFailure):
            return error.failure_class.value
        error = error.__cause__ or error.__context__
    return ""


class CircuitOpenError(ClassifiedFailure):
    """Circuit breaker is open — fail fast, do not hit the peer."""

    sent = False

    def __init__(self, target: str, *, reset_timeout_s: float) -> None:
        super().__init__(
            f"circuit open for {target!r}; retry after {reset_timeout_s:.1f}s",
            failure_class=FailureClass.UNAVAILABLE,
            code="CIRCUIT_OPEN",
        )
        self.target = target


class RetryExhausted(ClassifiedFailure):
    """Every try the retry policy allowed failed: ``attempts`` tries, ``cause`` the last failure.

    It keeps the class, code and ``sent`` of the failure that ended the tries, so what handled that failure before still
    handles this one; it adds that the tries are used up, which is what a breaker above retry counts once per call."""

    def __init__(self, cause: ClassifiedFailure, *, attempts: int) -> None:
        super().__init__(
            str(cause),
            failure_class=cause.failure_class,
            code=cause.code,
            attempts=attempts,
            retry_after_s=cause.retry_after_s,
        )
        self.cause = cause
        self.sent = cause.sent
        self.__cause__ = cause


class RouteFailed(ClassifiedFailure):
    """The route ``route`` of a name failed: ``cause`` is what left its stack, ``sent`` whether the request went out.

    The route stage raises it so the fallback layer can tell which route failed and whether trying another can run the
    call twice. The class and code are the cause's."""

    def __init__(self, route: str, cause: ClassifiedFailure, *, sent: bool | None = None) -> None:
        super().__init__(
            f"route {route!r} failed: {cause}",
            failure_class=cause.failure_class,
            code=cause.code,
            attempts=cause.attempts,
            retry_after_s=cause.retry_after_s,
        )
        self.route = route
        self.cause = cause
        self.sent = cause.sent if sent is None else sent
        self.__cause__ = cause


class RoutesExhausted(ClassifiedFailure):
    """Every route of the name that could be tried failed; ``failures`` holds each :class:`RouteFailed`, in order.

    The class is the failures' when they agree, else ``unavailable``: the name, not one route, is down."""

    def __init__(self, name: str, failures: tuple[RouteFailed, ...]) -> None:
        classes = {f.failure_class for f in failures}
        super().__init__(
            f"every route of {name!r} failed: " + "; ".join(f"{f.route}: {f.cause}" for f in failures),
            failure_class=classes.pop() if len(classes) == 1 else FailureClass.UNAVAILABLE,
            code="ROUTES_EXHAUSTED",
            attempts=sum(f.attempts for f in failures),
        )
        self.name = name
        self.failures = failures
        self.sent = any(f.sent for f in failures)


class NoRoute(ClassifiedFailure):
    """No route is left for the name: it has none, or every one it has was tried or skipped."""

    sent = False

    def __init__(self, name: str) -> None:
        super().__init__(f"no route serves {name!r}", failure_class=FailureClass.UNAVAILABLE, code="NO_ROUTE")
        self.name = name
