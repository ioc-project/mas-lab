#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared retry loop for LLM HTTP and tool dispatch.

What is decided (how many tries, when to wait, when to give up) is the table ``reliability/retry.machine.yaml``; this
module classifies a failure into the input of the table, logs the step and hands the wait to E-CLOCK. The sync and the
async loop are one class (``_Retrying``) around a ``call`` and a ``wait``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from mas.library.standard.lib.retry.log import log_exhausted, log_no_retry, log_recovered, log_retry
from mas.library.standard.lib.retry.policy import RetryPolicy
from mas.runtime.driver.executors import clock
from mas.runtime.reliability.classes import CircuitOpenError, ClassifiedFailure, RetryExhausted
from mas.runtime.reliability.tables import Run

T = TypeVar("T")
Classify = Callable[[BaseException], ClassifiedFailure]
ATTEMPT = 1  # the place of ``attempt`` among the variables of the table


def _stamp_retry_metadata(result: T, *, attempts: int, last: ClassifiedFailure | None) -> T:
    """Copy extra retries onto an EngineIoReturn so events can record them."""
    extra = max(0, attempts - 1)
    if extra <= 0:
        return result
    from mas.runtime.schema.ingress import EngineIoReturn

    if not isinstance(result, EngineIoReturn):
        return result
    update: dict[str, Any] = {"retry_attempts": max(int(result.retry_attempts or 0), extra)}
    if last is not None:
        if not result.failure_class:
            update["failure_class"] = last.failure_class.value
        if not result.failure_code:
            update["failure_code"] = last.code
    return result.model_copy(update=update)


def _sleep_for(policy: RetryPolicy, attempt: int, classified: ClassifiedFailure) -> tuple[float, float | None]:
    """Seconds to wait before the next try, and the server hint when it was used."""
    delay = policy.delay_for(attempt)
    server = classified.retry_after_s
    if not policy.honor_retry_after or server is None:
        return delay, None
    return max(delay, server), server


def _may_retry(classified: ClassifiedFailure, policy: RetryPolicy, idempotent: bool) -> bool:
    """Whether the policy tries a failure of this class again (the table says whether a try is left)."""
    if not policy.allows(classified.failure_class, idempotent=idempotent):
        return False
    # A server asking for longer than the cap wants the caller to come back much later: retrying now would
    # only be refused again, so the failure is returned instead.
    hint = classified.retry_after_s
    return not (policy.honor_retry_after and hint is not None and hint > max(0.0, policy.max_retry_after_s))


def _finish_failure(
    *,
    classified: ClassifiedFailure,
    out: str,
    attempt: int,
    attempts: int,
    breaker: Any | None,
    target: str,
) -> None:
    if breaker is not None and target:
        breaker.record_failure(target, classified.failure_class)
    log_fn = log_exhausted if out == "exhausted" else log_no_retry
    log_fn(
        target=target,
        failure_class=classified.failure_class.value,
        failure_code=classified.code,
        attempt=attempt + 1,
        max_attempts=attempts,
        message=str(classified),
    )


def as_classified(exc: BaseException, classify: Classify) -> ClassifiedFailure:
    if isinstance(exc, ClassifiedFailure):
        return exc
    return classify(exc)


class _Retrying:
    """One call under the table: the failure is classified into an input, the step is logged, the wait is data."""

    def __init__(self, policy: RetryPolicy, classify: Classify, breaker: Any | None, target: str, idempotent: bool):
        self.policy, self.classify, self.target, self.idempotent = policy, classify, target, idempotent
        self.breaker = breaker if breaker is not None and target else None
        self.attempts = max(1, policy.max_attempts)
        if self.breaker is not None:
            self.breaker.before_call(target)
        self.run = Run("retry", attempts=self.attempts)
        self.run.fire("start")
        self.last: ClassifiedFailure | None = None
        self.exhausted = False  # the table said the tries are used up (not that the first failure was not worth one)

    def final(self) -> ClassifiedFailure:
        """What the call raises when it is over: the last failure, as :class:`RetryExhausted` when its tries ran out."""
        assert self.last is not None
        return RetryExhausted(self.last, attempts=self.last.attempts) if self.exhausted else self.last

    def returned(self, result: T) -> T:
        self.run.fire("ok")
        attempt = self.run.state[ATTEMPT]
        if self.breaker is not None:
            self.breaker.record_success(self.target)
        log_recovered(target=self.target, attempts=attempt + 1)
        return _stamp_retry_metadata(result, attempts=attempt + 1, last=self.last)

    def opened(self) -> None:
        self.run.fire("open")

    def _classify(self, exc: BaseException) -> tuple[ClassifiedFailure, int, str]:
        attempt = self.run.state[ATTEMPT]
        classified = self.last = as_classified(exc, self.classify).with_attempts(attempt + 1)
        retryable = _may_retry(classified, self.policy, self.idempotent)
        return classified, attempt, "retryable_fail" if retryable else "final_fail"

    def _over(self, classified: ClassifiedFailure, attempt: int, out: str) -> bool:
        """The table said the call is over (not ``wait``): log it. Returns whether it has to wait instead."""
        if out == "wait":
            return True
        self.exhausted = out == "exhausted"
        _finish_failure(
            classified=classified,
            out=out,
            attempt=attempt,
            attempts=self.attempts,
            breaker=self.breaker,
            target=self.target,
        )
        return False

    def failed(self, exc: BaseException, nap: Callable[[float], None]) -> bool:
        """``True`` after waiting (E-CLOCK, ``nap``) for the next try; ``False`` when the call is over (``self.last`` is
        raised)."""
        classified, attempt, event = self._classify(exc)
        outs = self.run.drive(event, _Wait(self, classified, attempt, nap))
        return self._over(classified, attempt, outs[0])

    async def afailed(self, exc: BaseException, nap: Callable[[float], Awaitable[None]]) -> bool:
        classified, attempt, event = self._classify(exc)
        outs = await self.run.adrive(event, _Wait(self, classified, attempt, nap))
        return self._over(classified, attempt, outs[0])


class _Wait:
    """What E-CLOCK calls when the table says ``wait``: log the retry and wait for the delay the policy gives."""

    def __init__(self, retrying: _Retrying, classified: ClassifiedFailure, attempt: int, nap: Callable[[float], Any]):
        self.retrying, self.classified, self.attempt, self.nap = retrying, classified, attempt, nap

    def wait(self) -> Any:
        r, classified = self.retrying, self.classified
        delay, server_delay = _sleep_for(r.policy, self.attempt, classified)
        log_retry(
            target=r.target,
            failure_class=classified.failure_class.value,
            failure_code=classified.code,
            attempt=self.attempt + 1,
            max_attempts=r.attempts,
            delay_s=delay,
            message=str(classified),
            server_delay_s=server_delay,
        )
        return self.nap(delay)


def call_with_retry(
    fn: Callable[[], T],
    *,
    policy: RetryPolicy,
    classify: Classify,
    breaker: Any | None = None,
    target: str = "",
    idempotent: bool = True,
) -> T:
    """Run ``fn`` up to ``policy.max_attempts`` times.

    The circuit breaker (if any) is consulted *before* the first attempt and
    records failures that survive the retry budget. Each retry and the final
    exhaustion is logged on ``mas.runtime.reliability``.
    """
    retrying = _Retrying(policy, classify, breaker, target, idempotent)
    while True:
        try:
            result = fn()
        except CircuitOpenError:
            retrying.opened()
            raise
        except Exception as exc:
            if not retrying.failed(exc, clock.sleep):
                raise retrying.final() from exc
        else:
            return retrying.returned(result)


async def acall_with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy,
    classify: Classify,
    breaker: Any | None = None,
    target: str = "",
    idempotent: bool = True,
) -> T:
    """Async twin of :func:`call_with_retry` (``ainvoke`` / async HTTP)."""
    retrying = _Retrying(policy, classify, breaker, target, idempotent)
    while True:
        try:
            result = await fn()
        except CircuitOpenError:
            retrying.opened()
            raise
        except Exception as exc:
            if not await retrying.afailed(exc, clock.asleep):
                raise retrying.final() from exc
        else:
            return retrying.returned(result)
