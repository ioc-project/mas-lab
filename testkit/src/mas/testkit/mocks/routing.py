#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A fake provider for routing tests: scripted names and failures, a count of every call made to it.

``scanner()`` is what a provider directory asks for the names; ``call`` is what a route's stack runs. Both count, so a
test can say that reading a table or restoring a snapshot reached no provider."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

from mas.runtime.contracts.provider_directory import ScanUnsupported
from mas.runtime.reliability.classes import ClassifiedFailure, FailureClass
from mas.runtime.reliability.provider_caps import Probe


class FakeProvider:
    """``names`` are what a scan answers. ``fail`` is what the next calls do: ``""`` answer, ``"scan"`` fail a scan,
    ``"hang"`` never answer a scan, ``"unsupported"`` say a scan is not possible, ``"unavailable"`` / ``"transient"`` /
    ``"fatal"`` / ``"never_sent"`` fail ``call`` (``never_sent``: unavailable, the request did not leave)."""

    def __init__(self, provider: str, names: Sequence[str] = (), *, fail: str = "") -> None:
        self.provider, self.names, self.fail = provider, list(names), fail
        self.scans = 0
        self.probes = 0
        self.up = True  # what probe() answers
        self.calls: list[Any] = []

    @property
    def reached(self) -> int:
        """How many times anything reached this provider."""
        return self.scans + self.probes + len(self.calls)

    def prober(self) -> Callable[[], Any]:
        """What a provider directory runs as the health check: counts, and fails while ``up`` is false."""

        async def probe() -> Probe:
            self.probes += 1
            return Probe(ok=self.up, error="" if self.up else f"{self.provider} is down")

        return probe

    def scanner(self) -> Callable[[], Any]:
        async def scan() -> Sequence[str]:
            self.scans += 1
            if self.fail == "hang":
                await asyncio.sleep(3600)
            if self.fail == "unsupported":
                raise ScanUnsupported(self.provider)
            if self.fail == "scan":
                raise ClassifiedFailure(f"{self.provider} is down", failure_class=FailureClass.UNAVAILABLE)
            return list(self.names)

        return scan

    async def call(self, payload: Any = None) -> str:
        self.calls.append(payload)
        failure = {
            "unavailable": FailureClass.UNAVAILABLE,
            "transient": FailureClass.TRANSIENT,
            "fatal": FailureClass.FATAL,
        }
        if self.fail in failure:
            raise ClassifiedFailure(f"{self.provider} failed", failure_class=failure[self.fail], code=self.fail.upper())
        if self.fail == "never_sent":
            exc = ClassifiedFailure(f"{self.provider} refused", failure_class=FailureClass.UNAVAILABLE, code="REFUSED")
            exc.sent = False
            raise exc
        return self.provider
