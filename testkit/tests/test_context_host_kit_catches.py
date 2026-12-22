#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The context host kit is mutation-tested: each broken host turns its named invariant red; the reference host and the
default host of the runtime pass every invariant (no invariant is vacuous: each has a mutant and a passing subject)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from kit_rows import one_row
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.contracts.context_host import ArchiveFull, ContextHost, ContextHostError
from mas.runtime.schema.ingress import CtxAssemblyComplete
from mas.runtime.state.fields import PluginState
from mas.testkit.contracts.context_host import (
    INVARIANTS,
    ContextHostConformance,
    ContextHostSubject,
    ListContextHost,
    run_invariants,
)


class NoSchema(ListContextHost):
    PARAMS_SCHEMA = {}


class WrongId(ListContextHost):
    def complete(self, request):
        return CtxAssemblyComplete(collect_id="default")


class ForgetsHistory(ListContextHost):
    def import_state(self, state):
        super().import_state(state)
        self.turn_history = []


class Aliases(ListContextHost):
    def export_state(self):
        state = super().export_state()
        state.committed_messages = self.committed
        state.turn_history = self.turn_history
        return state


class CommitsTheUserTwice(ListContextHost):
    async def note_agent_response(self, text):
        user = self._user
        await super().note_agent_response(text)
        self._user = user


class ProjectsAgain(ListContextHost):
    def project(self, rows):
        self._seen = set()
        super().project(rows)


class ResetKeepsTheTurns(ListContextHost):
    def reset_conversation(self):
        self._user = ""


@dataclass
class _Map(PluginState):
    pass


class BindsEveryTime(ListContextHost):
    binds = 0

    def bind_state(self, registry, *, agent_id):
        type(self).binds += 1
        registry.declare(f"ctx-{type(self).binds}", _Map(), owner="kernel", kind="kernel")


MUTANTS = [
    (NoSchema, "CH-01"),
    (WrongId, "CH-02"),
    (ForgetsHistory, "CH-03"),
    (Aliases, "CH-04"),
    (CommitsTheUserTwice, "CH-05"),
    (ProjectsAgain, "CH-06"),
    (ResetKeepsTheTurns, "CH-07"),
    (BindsEveryTime, "CH-08"),
]


def verdict(cls: type, inv_id: str) -> str:
    return one_row(run_invariants(ContextHostSubject(cls, cls.__name__), [inv_id]))[2]


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize("cls", [ListContextHost, AutoCtxAssembler], ids=["reference", "default host"])
def test_passing_hosts_are_correct(cls: type) -> None:
    assert {i: verdict(cls, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_the_default_host_and_the_reference_are_context_hosts() -> None:
    assert isinstance(AutoCtxAssembler(), ContextHost)
    assert isinstance(ListContextHost(), ContextHost)


def test_a_full_archive_is_a_context_host_error() -> None:
    assert issubclass(ArchiveFull, ContextHostError)


class TestReferenceConformance(ContextHostConformance):
    make = staticmethod(ListContextHost)


class TestDefaultHostConformance(ContextHostConformance):
    make = staticmethod(AutoCtxAssembler)
