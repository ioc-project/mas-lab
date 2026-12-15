#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The step kit is mutation-tested: each broken step turns its named invariant red; registered steps pass."""

from __future__ import annotations

import os
from typing import Any

import pytest

pytest.importorskip("mas.lab.benchmark.pipeline.core", reason="the lab bench component is not on the path")

from mas.lab.benchmark.pipeline.core import ConfigParam, PipelineStep  # noqa: E402
from mas.lab.benchmark.pipeline.models import StepOutput  # noqa: E402
from mas.runtime.registry import get_registry  # noqa: E402
from mas.testkit.contracts.step import (  # noqa: E402
    INVARIANTS,
    StepConformance,
    StepSubject,
    run_invariants,
    subject_for,
)


class Plain(PipelineStep):
    """A step that declares everything but whether it may run beside process workers."""

    type = "good"
    PARAMS = [ConfigParam("rate", float, 1.0), ConfigParam("label", str, "x")]

    async def execute(self, ctx):
        (ctx.output_dir / "done.txt").write_text("done", encoding="utf-8")
        return StepOutput(data={"rows": 3}, files=[ctx.output_dir / "done.txt"])

    def outputs_exist(self, output_dir):
        return output_dir.is_dir() and any(output_dir.iterdir())


class Good(Plain):
    worker_safe = True

    def on_batch(self, batch, ctx):
        self.__dict__.setdefault("folded", []).extend(str(r.get("kind")) for r in batch if isinstance(r, dict))


class WrongSafe(Good):
    worker_safe = "sometimes"


class SyncExecute(Good):
    def execute(self, ctx):  # not a coroutine
        return None


class WrongType(Good):
    type = "other"


class Scribbles(Good):
    def __init__(self, name, config, **kw):
        config["seen"] = True
        super().__init__(name, config, **kw)


class SharedList(Good):
    shared: list = []

    def __init__(self, name, config, depends_on=None, **kw):
        super().__init__(name, config, depends_on=depends_on, **kw)
        if depends_on is None:
            self.depends_on = SharedList.shared


class NoClamp(Good):
    def __init__(self, name, config, concurrency=1, **kw):
        super().__init__(name, config, concurrency=concurrency, **kw)
        self.concurrency = concurrency


class TwicePar(Good):
    PARAMS = [ConfigParam("rate", float, 1.0), ConfigParam("rate", str, "x")]


class BadDefault(Good):
    PARAMS = [ConfigParam("rate", float, "fast")]


class IgnoresPersist(Good):
    def is_persistent(self):
        return False


class WritesOnAsk(Good):
    def outputs_exist(self, output_dir):
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "probe").write_text("x")
        return True


class StringsOut(Good):
    @property
    def output_artifacts(self):
        return list(self.out)


class Rude(Good):
    def on_batch(self, batch, ctx):
        batch.append({"kind": "x"})


class Raises(Good):
    def on_batch(self, batch, ctx):
        raise RuntimeError("no ctx")


class PatchesEnv(Good):
    def __init__(self, name, config, **kw):
        super().__init__(name, config, **kw)
        os.environ[f"KIT_STEP_PATCH_{len(os.environ)}"] = "1"  # a new name each time: a leftover cannot hide it


class Liar(Plain):
    """Declares nothing, and says it is safe beside process workers."""

    @classmethod
    def declared_worker_safe(cls):
        return True


class CrashesOnUnknownKey(Good):
    def __init__(self, name, config, **kw):
        if "zz_unknown" in config:
            config["zz_unknown"].lower()  # a list or a text: the step assumed one
            raise AttributeError("no such thing")
        super().__init__(name, config, **kw)


class RefusesUnknownKeyBlank(Good):
    def __init__(self, name, config, **kw):
        if "x-unknown" in config:
            raise ValueError("")
        super().__init__(name, config, **kw)


class PositionalOnly(Good):
    def __init__(self, n, c, depends_on=None, **kw):
        super().__init__(n, c, depends_on=depends_on, **kw)


class MutatesBatch(Good):
    def on_batch(self, batch, ctx):
        for rec in batch:
            rec["seen"] = True


class CrashesOnOddRecord(Good):
    def on_batch(self, batch, ctx):
        for rec in batch:
            rec["kind"].lower()


class ReturnsNothing(Good):
    async def execute(self, ctx):
        return None


class WritesInCwd(Good):
    async def execute(self, ctx):
        open("stray.txt", "w").write("x")
        return await super().execute(ctx)


class DialsOut(Good):
    async def execute(self, ctx):
        import socket

        try:
            socket.create_connection(("203.0.113.9", 80), timeout=0.2)
        except OSError:
            pass
        return await super().execute(ctx)


class Counts(Good):
    calls = 0

    async def execute(self, ctx):
        type(self).calls += 1
        return StepOutput(data={"call": type(self).calls})


class PatchesEnvOnRun(Good):
    async def execute(self, ctx):
        os.environ["MAS_KIT_STEP_LEAK"] = "1"
        return await super().execute(ctx)


class EditsItsConfig(Good):
    async def execute(self, ctx):
        self.config["touched"] = True
        return await super().execute(ctx)


class CrashesOnRun(Good):
    async def execute(self, ctx):
        return StepOutput(data={"n": self.config.get("rows").get("n")})


def verdict(cls: type, inv_id: str) -> str:
    (row,) = run_invariants(StepSubject(lambda n, c, **k: cls(n, c, **k), "good"), [inv_id])
    return row[2]


MUTANTS = [
    (SyncExecute, "ST-01"),
    (WrongType, "ST-02"),
    (Scribbles, "ST-03"),
    (SharedList, "ST-03"),
    (NoClamp, "ST-04"),
    (TwicePar, "ST-05"),
    (BadDefault, "ST-05"),
    (IgnoresPersist, "ST-06"),
    (WritesOnAsk, "ST-07"),
    (StringsOut, "ST-08"),
    (Rude, "ST-09"),
    (Raises, "ST-09"),
    (WrongSafe, "ST-10"),
    (PatchesEnv, "ST-11"),
    (Liar, "ST-11"),
    (CrashesOnUnknownKey, "ST-12"),
    (RefusesUnknownKeyBlank, "ST-12"),
    (PositionalOnly, "ST-13"),
    (MutatesBatch, "ST-14"),
    (CrashesOnOddRecord, "ST-14"),
    (ReturnsNothing, "ST-15"),
    (WritesInCwd, "ST-15"),
    (DialsOut, "ST-15"),
    (Counts, "ST-15"),
    (PatchesEnvOnRun, "ST-15"),
    (EditsItsConfig, "ST-15"),
    (CrashesOnRun, "ST-15"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL: dict[str, set[str]] = {
    "SharedList": {"ST-15"},
    "SyncExecute": {"ST-15"},
    "Scribbles": {"ST-12", "ST-13"},
    "Rude": {"ST-14"},
    "Raises": {"ST-14"},
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    SharedList.shared.clear()
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_a_step_that_declares_nothing_is_not_checked_for_workers() -> None:
    assert verdict(Plain, "ST-10") == "skip"


def test_a_step_that_needs_a_config_is_not_checked_not_passed() -> None:
    class Needs(Good):
        def __init__(self, name, config, **kw):
            if "key" not in config:
                raise ValueError("'key' is required in config")
            super().__init__(name, config, **kw)

    rows = run_invariants(StepSubject(lambda n, c, **k: Needs(n, c, **k), "good"))
    assert {r[2] for r in rows} == {"skip"}


class TestGoodConformance(StepConformance):
    step_class = Good
    step_name = "good"


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "step")


def test_the_registered_steps_are_the_ones_the_kit_knows() -> None:
    assert len(_registered()) >= 59 or not _registered(), "fewer steps than the lab declares: check the library paths"


def _params():
    for name in _registered():
        for inv_id in INVARIANTS:
            yield pytest.param(name, inv_id, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_step_holds(name: str, inv_id: str) -> None:
    cls: Any = get_registry().resolve_by_type("step", name).load_class()
    if (name, inv_id) in FINDINGS:
        pytest.xfail(f"FINDING: {FINDINGS[name, inv_id]}")
    (row,) = run_invariants(subject_for(cls, name, {}), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"


FINDINGS = {
    (
        "diff_trajectories",
        "ST-15",
    ): "execute with an empty config crashes with a TypeError (StepOutput has no 'artifacts' field)",  # noqa: E501
    (
        "experiment",
        "ST-15",
    ): "execute with an empty config crashes with an UnboundLocalError ('dataset') instead of a ValueError",  # noqa: E501
}


@pytest.mark.parametrize(
    ("name", "inv_id"),
    [
        pytest.param(n, i, marks=pytest.mark.xfail(strict=True, reason=f"FINDING: {w}"))
        for (n, i), w in FINDINGS.items()
    ],
)
def test_registered_step_finding(name: str, inv_id: str) -> None:
    cls: Any = get_registry().resolve_by_type("step", name).load_class()
    (row,) = run_invariants(subject_for(cls, name, {}), [inv_id])
    assert row[2] == "ok", row[3]
