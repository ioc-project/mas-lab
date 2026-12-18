#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The step kit is mutation-tested: each broken step turns its named invariant red; registered steps pass."""

from __future__ import annotations

import os
from typing import Any

import pytest

# The lab bench component is installed by `task install-dev`; a missing one is an error, not a skipped file.
from mas.lab.benchmark.pipeline.core import ConfigParam, PipelineStep
from mas.lab.benchmark.pipeline.models import StepOutput
from mas.runtime.registry import get_registry
from mas.testkit.contracts.step import (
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


class Narrow(Good):
    """A builder that takes no concurrency or resource: the pipeline sets them after it is built."""

    def __init__(self, name, config, depends_on=None, phase="post"):
        super().__init__(name, config, depends_on, phase)


class NarrowBlank(Narrow):
    resource = " "


class UsesUpstream(Good):
    KIT_EXECUTE = {"upstream": {"up": {"data": {"rows": [1, 2]}}}}

    async def execute(self, ctx):
        return StepOutput(data={"n": len(ctx.step_outputs["up"].data["rows"])})


class EatsUpstream(UsesUpstream):
    async def execute(self, ctx):
        ctx.step_outputs["up"].data["rows"].pop()
        return StepOutput(data={})


class UsesWorld(Good):
    """Acts on the run it is part of through the environment port, as the environment steps do."""

    KIT_EXECUTE = {"world": True}

    async def execute(self, ctx):
        from mas.library.standard.lib.environment_port import get_environment_port

        control, session = get_environment_port().context().target(None, capability="pause")
        control.pause(session, reason="kit")
        return StepOutput(data={"session": session})


class NeedsAFile(Good):
    KIT_EXECUTE = {
        "setup": lambda sb: (sb.out / "in.txt").write_text("in", encoding="utf-8"),
        "config": {"p": "{out}/in.txt"},
    }

    async def execute(self, ctx):
        from pathlib import Path

        return StepOutput(data={"text": Path(self.config["p"]).read_text(encoding="utf-8")})


class OverwritesItsInput(NeedsAFile):
    async def execute(self, ctx):
        from pathlib import Path

        Path(self.config["p"]).write_text("changed", encoding="utf-8")
        return StepOutput(data={})


class PrintsAnAddress(Good):
    """An object whose text carries its address says the same twice."""

    async def execute(self, ctx):
        return StepOutput(data={"thing": object()})


def verdict(cls: type, inv_id: str) -> str:
    rows = run_invariants(StepSubject(lambda n, c, **k: cls(n, c, **k), "good"), [inv_id])
    return rows[0][2] if rows else "outside"  # an invariant about a feature the step lacks is not in its contract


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
    (EatsUpstream, "ST-15"),
    (OverwritesItsInput, "ST-15"),
    (NarrowBlank, "ST-04"),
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
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    SharedList.shared.clear()
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


@pytest.mark.parametrize("cls", [Narrow, UsesUpstream, UsesWorld, NeedsAFile, PrintsAnAddress])
def test_a_step_with_what_it_reads_is_run_and_passes(cls: type) -> None:
    assert {i: verdict(cls, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


def test_a_builder_without_concurrency_or_resource_is_asked_for_its_default_resource_only() -> None:
    assert verdict(Narrow, "ST-04") == "ok"
    assert verdict(NarrowBlank, "ST-04") == "fail"


def test_a_step_whose_input_the_kit_cannot_make_fails() -> None:
    class NoInput(NeedsAFile):
        KIT_EXECUTE = {"setup": lambda sb: 1 / 0}

    assert verdict(NoInput, "ST-15") in ("fail", "error")


def test_a_step_that_declares_nothing_optional_is_not_held_to_it() -> None:
    # kills: worker_safe and the batch fold asked of a step that declares neither, or listed as skipped
    assert verdict(Plain, "ST-10") == "outside"
    assert verdict(Plain, "ST-14") == "outside"
    rows = run_invariants(StepSubject(lambda n, c, **k: Plain(n, c, **k), "good"))
    assert {r[0] for r in rows} == set(INVARIANTS) - {"ST-10", "ST-14"}
    assert {r[2] for r in rows} == {"ok"}, rows


def test_a_step_that_needs_a_config_the_kit_does_not_know_fails() -> None:
    class Needs(Good):
        def __init__(self, name, config, **kw):
            if "key" not in config:
                raise ValueError("'key' is required in config")
            super().__init__(name, config, **kw)

    rows = run_invariants(StepSubject(lambda n, c, **k: Needs(n, c, **k), "good"))
    assert {r[2] for r in rows} <= {"fail", "error"}, rows


def test_a_step_that_needs_a_config_is_built_from_the_one_the_kit_knows() -> None:
    class Needs(Good):
        def __init__(self, name, config, **kw):
            if "key" not in config:
                raise ValueError("'key' is required in config")
            super().__init__(name, config, **kw)

    rows = run_invariants(StepSubject(lambda n, c, **k: Needs(n, {"key": 1, **c}, **k), "good", {"key": 1}))
    assert [r for r in rows if r[2] != "ok"] == []


def test_a_step_class_made_inside_a_function_is_built_by_the_pipeline_all_the_same() -> None:
    # kills: ST-13 left unchecked for a class that has no path (the checks of the tests below build theirs inline)
    class Local(Good):
        pass

    assert "<locals>" in Local.__qualname__
    assert verdict(Local, "ST-13") == "ok"


class TestGoodConformance(StepConformance):
    step_class = Good
    step_name = "good"


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "step")


def test_every_step_the_kit_describes_is_registered() -> None:
    from mas.testkit.contracts.step import REGISTERED_EXECUTE

    assert set(REGISTERED_EXECUTE) <= set(_registered()) or not _registered()


@pytest.mark.parametrize("name", sorted(__import__("mas.testkit.contracts.step", fromlist=["x"]).REGISTERED_EXECUTE))
def test_a_registered_step_the_kit_describes_is_run_not_skipped(name: str) -> None:
    if name not in _registered():
        pytest.skip("the step is not installed")
    cls: Any = get_registry().resolve_by_type("step", name).load_class()
    (row,) = run_invariants(subject_for(cls, name, {}), ["ST-15"])
    assert row[2] != "skip", row[3]  # ok, or a failure the step owns


def test_the_registered_steps_are_the_ones_the_kit_knows() -> None:
    assert len(_registered()) >= 59 or not _registered(), "fewer steps than the lab declares: check the library paths"
