#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lifecycle_hook kit is mutation-tested: each broken hook turns its named invariant red; the real one passes."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from mas.library.standard.plugins.hooks.log_hook import LogHook
from mas.runtime.secrets import SecretRef
from mas.testkit.contracts.lifecycle_hook import (
    INVARIANTS,
    LifecycleHookConformance,
    LifecycleHookSubject,
    load_target,
    run_invariants,
)

SCHEMA = {"type": "object", "additionalProperties": False, "properties": {"note": {"type": "string"}}}


class Good:
    kind = "lifecycle_hook"
    PARAMS_SCHEMA = SCHEMA
    events = frozenset({"agent.opened", "agent.closed", "run.started", "run.ended"})

    def check(self, run, params):
        return []

    def on(self, event, ctx):
        ctx.log.info("hook %s: %s", ctx.hook_id, event)


class WrongKind(Good):
    kind = "other"


class BadSchema(Good):
    PARAMS_SCHEMA = {"type": "object", "required": 5}


class NotAnObject(Good):
    PARAMS_SCHEMA = {"type": "string"}


class NoEvents(Good):
    events = frozenset()


class UnknownEvent(Good):
    events = frozenset({"agent.opened", "run.finished"})


class CheckReturnsText(Good):
    def check(self, run, params):
        return "nothing"


class CheckWrites(Good):
    def check(self, run, params):
        Path("checked").write_text("x")
        return []


class CheckPrints(Good):
    def check(self, run, params):
        print("checking")
        return []


class OnceOnly(Good):
    seen: set = frozenset()

    def on(self, event, ctx):
        if event in self.seen:
            raise RuntimeError("again")
        self.seen = self.seen | {event}


class NeedsOpen(Good):
    def on(self, event, ctx):
        if event.endswith(("closed", "ended")):
            raise RuntimeError("never opened")


class LogsSecret(Good):
    def on(self, event, ctx):
        ctx.log.info("token %s", ctx.reveal(SecretRef(name="t")))


class RaisesSecret(Good):
    def on(self, event, ctx):
        raise RuntimeError(f"failed with {ctx.reveal(SecretRef(name='t'))}")


class CommitNeedsPrepare(Good):
    def commit(self, event, ctx):
        raise RuntimeError("no prepare before")


class AbortLogsSecret(Good):
    def abort(self, event, ctx):
        ctx.log.info("token %s", ctx.reveal(SecretRef(name="t")))


class CommitRaisesSecret(Good):
    def commit(self, event, ctx):
        raise RuntimeError(f"failed with {ctx.reveal(SecretRef(name='t'))}")


class BlockingIsText(Good):
    blocking = "yes"


class TakesArgument(Good):
    def __init__(self, root):
        self.root = root


class ReadsEnvironment(Good):
    def on(self, event, ctx):
        os.environ.get("MUTANT_TOKEN")


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(LifecycleHookSubject(cls, cls.__name__), [inv_id])
    return row[2]


MUTANTS = [
    (WrongKind, "LH-01"),
    (BadSchema, "LH-01"),
    (NotAnObject, "LH-01"),
    (NoEvents, "LH-02"),
    (UnknownEvent, "LH-02"),
    (CheckReturnsText, "LH-03"),
    (CheckWrites, "LH-03"),
    (CheckPrints, "LH-03"),
    (OnceOnly, "LH-04"),
    (NeedsOpen, "LH-04"),
    (LogsSecret, "LH-05"),
    (RaisesSecret, "LH-05"),
    (TakesArgument, "LH-06"),
    (BlockingIsText, "LH-08"),
    (ReadsEnvironment, "LH-07"),
    (CommitNeedsPrepare, "LH-09"),
    (AbortLogsSecret, "LH-09"),
    (CommitRaisesSecret, "LH-09"),
]


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


def test_a_hook_that_starts_an_event_loop_does_not_fail_the_environment_check() -> None:
    import asyncio

    class RunsALoop(Good):
        def on(self, event, ctx):
            asyncio.run(asyncio.sleep(0))  # the loop reads PYTHONASYNCIODEBUG itself

    assert verdict(RunsALoop, "LH-07") == "ok"


def test_a_hook_that_needs_parameters_and_lists_no_example_fails_the_kit_rather_than_skipping() -> None:
    class Needs(Good):
        PARAMS_SCHEMA = {**SCHEMA, "required": ["note"]}

    rows = {r[0]: r[2] for r in run_invariants(LifecycleHookSubject(Needs, "needs"))}
    assert rows["LH-01"] == "fail"
    assert not {"LH-03", "LH-04", "LH-05", "LH-07"} & set(rows)  # they need an example to run with


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_load_target_reads_a_registered_name_and_module_class() -> None:
    assert load_target("log") == (LogHook, "log")
    assert load_target("mas.library.standard.plugins.hooks.log_hook:LogHook")[0] is LogHook


class TestLogHookConformance(LifecycleHookConformance):
    plugin_class = LogHook


def test_the_kit_restores_the_process() -> None:
    env, cwd, handlers = os.environ, os.getcwd(), list(logging.getLogger().handlers)
    run_invariants(LifecycleHookSubject(Good, "good"))
    assert os.environ is env and os.getcwd() == cwd and logging.getLogger().handlers == handlers
