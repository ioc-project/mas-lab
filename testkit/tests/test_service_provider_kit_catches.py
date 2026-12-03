#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The service_provider kit is mutation-tested: each broken provider turns its invariant red; the real one passes."""

from __future__ import annotations

import os
import signal

import pytest
from mas.ctl.service.providers import ComposeProvider, ProcessProvider
from mas.ctl.service.spec import ServiceError
from mas.testkit.contracts.service_provider import (
    INVARIANTS,
    ServiceProviderConformance,
    ServiceProviderSubject,
    run_invariants,
)


class Good(ProcessProvider):
    pass


class AcceptsEmpty(Good):
    def prepare(self, spec, handle):
        return None


class TakesArgument(Good):
    def __init__(self, root):
        self.root = root


class NeverHealthy(Good):
    def health(self, spec, handle):
        return False


class AlwaysRunning(Good):
    def status(self, spec, handle, env):
        return True


class NeverRunning(Good):
    def status(self, spec, handle, env):
        return False


class StopsOnce(Good):
    def stop(self, spec, handle, env, grace_s):
        if getattr(self, "_stopped", False):
            raise ServiceError("already stopped")
        self._stopped = True
        return super().stop(spec, handle, env, grace_s)


class StopReturnsNone(Good):
    def stop(self, spec, handle, env, grace_s):
        super().stop(spec, handle, env, grace_s)


class KillsLeaderOnly(Good):
    def stop(self, spec, handle, env, grace_s):
        os.kill(handle.pid, signal.SIGKILL)
        handle.proc.wait()
        return True


class FalseOnExit(Good):
    def health(self, spec, handle):
        if handle.proc is not None and handle.proc.poll() is not None:
            return False
        return super().health(spec, handle)


class LogsEnvironment(Good):
    def start(self, spec, handle, env):
        super().start(spec, handle, env)
        with handle.log_path.open("ab") as log:
            log.write(repr(dict(env())).encode())


class ErrorShowsEnvironment(Good):
    def start(self, spec, handle, env):
        try:
            super().start(spec, handle, env)
        except ServiceError as exc:
            raise ServiceError(f"{exc} env={dict(env())}") from exc


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(ServiceProviderSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (AcceptsEmpty, "SP-01"),
    (TakesArgument, "SP-02"),
    (NeverHealthy, "SP-03"),
    (AlwaysRunning, "SP-04"),
    (NeverRunning, "SP-04"),
    (StopsOnce, "SP-05"),
    (StopReturnsNone, "SP-05"),
    (KillsLeaderOnly, "SP-06"),
    (FalseOnExit, "SP-07"),
    (LogsEnvironment, "SP-08"),
    (ErrorShowsEnvironment, "SP-08"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_the_compose_provider_is_checked_for_prepare_and_not_checked_for_the_rest() -> None:
    rows = {r[0]: r[2] for r in run_invariants(ServiceProviderSubject(ComposeProvider, "compose"))}
    assert rows["SP-01"] == "ok" and rows["SP-02"] == "ok"
    assert {rows[i] for i in INVARIANTS if i not in ("SP-01", "SP-02")} == {"skip"}


def test_a_registered_name_resolves_through_the_kit() -> None:
    from mas.testkit.contracts.service_provider import load_target

    assert load_target("process")[0] is ProcessProvider


class TestProcessConformance(ServiceProviderConformance):
    plugin_class = ProcessProvider
