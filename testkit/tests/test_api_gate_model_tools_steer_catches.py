#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The model, tools and steer doors are mutation-tested: each broken door turns its kit invariant red.

A summarizer reaches the model only through the ``model.call`` the host gives it (SM-13). A design pattern asks the host
for a model call, a tool call or a steer only through what it declared, and the kernel refuses the rest (DP-36)."""

from __future__ import annotations

import pytest
from kit_rows import one_row
from mas.library.standard.plugins.context.summarizer import DropSummarizer, LlmSummarizer
from mas.library.standard.plugins.design_patterns.react import ReactPlugin
from mas.runtime.boundary import pattern_gate
from mas.testkit.contracts import design_pattern as dp
from mas.testkit.contracts import summarizer as sm
from mas.testkit.contracts.design_pattern_world import Subject

SPEC = {"communication": {"peers": ["b", "c"]}}


def _sm(cls: type, **kw) -> str:
    return one_row(sm.run_invariants(sm.SummarizerSubject(lambda **o: cls(**o), cls.__name__), ["SM-13"]))[2]


def _dp(cls: type) -> str:
    target = f"{cls.__module__}:{cls.__qualname__}"
    return one_row(dp.run_invariants(Subject(cls, "react", SPEC, target=target), ["DP-36"]))[2]


# ---- the gates hold -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [LlmSummarizer, DropSummarizer])
def test_the_library_summarizers_pass(cls: type) -> None:
    assert _sm(cls) == "ok"


def test_the_library_react_pattern_passes() -> None:
    assert _dp(ReactPlugin) == "ok"


# ---- summarizer mutants -------------------------------------------------------------------------------------------


class KeepsTheEngine(LlmSummarizer):
    """Holds the engine it was bound to: the model is reachable by a path the host does not gate."""

    def bind_engine(self, engine, **kw):
        super().bind_engine(engine, **kw)
        self.engine = engine


class DropThatKeepsTheEngine(DropSummarizer):
    def bind_engine(self, engine, **_kw):
        self.engine = engine


@pytest.mark.parametrize("cls", [KeepsTheEngine, DropThatKeepsTheEngine])
def test_a_summarizer_that_keeps_the_engine_is_caught(cls: type) -> None:
    assert _sm(cls) in ("fail", "error")


def test_a_summarizer_with_no_declaration_is_caught() -> None:
    class Silent:
        def summarize(self, messages):
            return None

    assert _sm(Silent) in ("fail", "error")


@pytest.mark.parametrize("how", ["no_gate", "silent"])
def test_a_summarizer_gate_that_does_not_hold_is_caught(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    from mas.runtime.boundary import apis

    real = apis.build_api

    def build(kind, plugin, declared, doors, **kw):  # noqa: ANN001, ANN202
        if how == "silent":
            kw["emit"] = lambda _event: None
        api = real(kind, plugin, declared, doors, **kw)
        if how == "no_gate":
            for name, door in doors.items():
                group, _, leaf = name.partition(".")
                setattr(getattr(api, group), leaf, door)
        return api

    monkeypatch.setattr(apis, "build_api", build)
    monkeypatch.setattr("mas.runtime.boundary.model_doors.build_api", build)
    monkeypatch.setattr("mas.testkit.contracts.base.build_api", build, raising=False)
    assert _sm(LlmSummarizer) in ("fail", "error")


# ---- design pattern mutants ---------------------------------------------------------------------------------------


class AsksTheModelUndeclared(ReactPlugin):
    USES = frozenset({"tools.call", "steer.interrupt", "steer.redirect"})


class AsksToolsUndeclared(ReactPlugin):
    USES = frozenset({"model.call", "steer.interrupt", "steer.redirect"})
    SENDS_TOOL_CALLS = False


class TakesNoSteer(ReactPlugin):
    USES = frozenset({"model.call", "tools.call"})


@pytest.mark.parametrize("cls", [AsksTheModelUndeclared, AsksToolsUndeclared, TakesNoSteer])
def test_a_pattern_that_asks_for_more_than_it_declared_is_caught(cls: type) -> None:
    assert _dp(cls) in ("fail", "error")


def test_a_kernel_that_takes_what_was_not_declared_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern_gate.PatternGate, "refused_symbol", lambda self, egress: None)
    assert _dp(ReactPlugin) in ("fail", "error")


def test_a_kernel_that_takes_a_steer_that_was_not_declared_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern_gate.PatternGate, "refused_steer", lambda self, *, idle: None)
    assert _dp(TakesNoSteer) in ("fail", "error")
