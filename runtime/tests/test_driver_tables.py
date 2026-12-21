# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""A table is driven by the generic loop: the same ``drive`` (async) and ``drive_sync`` as the kernel, named executors,
a ``Fault`` for an executor that raises, and machines checked when they load. The tables here are the ones a plugin
would ship, over a group of the tests' own (``fake``): the plugins' own tables are tested with the plugins."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from mas.runtime.driver.executors import ctx_calls
from mas.runtime.driver.executors.ctx_calls import CtxCalls
from mas.runtime.driver.loop import Executor, NeedsLoop, UnservedCommand, serving
from mas.runtime.driver.tables import Do, Driven, Said
from mas.runtime.edge.bus import UndeclaredAnswer
from mas.runtime.machines import checks, groups, spec
from mas.runtime.reliability.tables import Run

HERE = Path(__file__).parent / "tables"
groups.serve_group("fake", "E-FAKE")
LINK = spec.load_file(HERE / "fake_link.machine.yaml")
EXECUTOR = CtxCalls("E-FAKE", "fake")
TABLE = ctx_calls.table(EXECUTOR)


class Layers:
    """What E-FAKE calls for a link that opens three things."""

    def __init__(self, fail_at: int | None = None) -> None:
        self.log: list[str] = []
        self.fail_at = fail_at

    def open(self) -> None:
        for n in range(3):
            self.log.append(f"open{n}")
            if n == self.fail_at:
                raise RuntimeError(f"open {n}")

    def close(self) -> None:
        self.log.append("close")


def _life() -> Driven:
    return Driven(LINK, TABLE)


def test_a_sync_run_gives_what_machine_run_gives_and_runs_the_commands():
    life, layers = _life(), Layers()
    state, outs, accepted = life.run(("no", "no"), "start", layers)
    assert (state, outs, accepted) == (("yes", "no"), ["run", "started"], True)
    assert layers.log == ["open0", "open1", "open2"]
    assert life.fire(state, "start", layers) == (state, "noop", True)  # a table that says noop asks for nothing
    state, outs, _ = life.run(state, "stop", layers)
    assert (state, outs, layers.log[-1]) == (("yes", "yes"), ["run"], "close")


def test_a_command_that_raises_is_a_fault_the_table_may_answer_and_the_error_is_raised_at_the_end():
    kept: list[tuple] = []
    life, layers = _life(), Layers(fail_at=1)
    with pytest.raises(RuntimeError, match="open 1"):
        life.run(("no", "no"), "start", layers, keep=kept.append)
    # open_failed is the input the table takes for it (its on_raise), and its rule asks to close (the unwind)
    assert layers.log == ["open0", "open1", "close"]
    assert kept and kept[0][0] == "no"


def test_a_command_without_an_on_return_tells_the_table_nothing():
    pings: list[str] = []

    class Peer:
        def ping(self) -> None:
            pings.append("ping")

    state, outs, _ = _life().run(("no", "no"), "ping", Peer())
    assert (state, outs, pings) == (("no", "no"), ["pong"], ["ping"])


def test_a_sync_loop_refuses_an_executor_that_waits_on_an_event_loop():
    class Peer:
        async def ping(self) -> None: ...

    with pytest.raises(NeedsLoop):
        _life().run(("no", "no"), "ping", Peer())


def test_the_async_loop_awaits_the_call_and_feeds_the_answer():
    seen: list[str] = []

    class Peer:
        async def open(self) -> None:
            await asyncio.sleep(0)
            seen.append("open")

        def close(self) -> None:
            seen.append("close")

    async def go():
        a = await _life().arun(("no", "no"), "start", Peer())
        b = await _life().arun(("yes", "no"), "stop", Peer())
        return a, b

    a, b = asyncio.run(go())
    assert a == (("yes", "no"), ["run", "started"], True)
    assert b == (("yes", "yes"), ["run"], True) and seen == ["open", "close"]


def test_the_state_is_read_again_before_each_answer_when_the_owner_says_so():
    class Peer:
        async def open(self) -> None:
            record["started"] = "yes"  # the call settled the link itself

    record = {"started": "no"}

    async def go():
        return await _life().arun(("no", "no"), "start", Peer(), again=lambda: (record["started"], "no"))

    state, outs, _ = asyncio.run(go())
    assert outs == ["run", "stray"] and state[0] == "yes"


def test_a_table_that_asks_for_nothing_is_stepped_directly():
    plain = Driven(spec.load("lock"), TABLE)
    assert not plain.asks
    init = plain.machine.initial()
    assert plain.run(init, "acquire")[1] == [plain.machine.run(init, "acquire")[1]]


def test_a_wait_is_a_command_and_the_tick_comes_back_from_the_loop():
    class Nap:
        slept: list[float] = []

        def wait(self) -> None:
            self.slept.append(0.5)

    nap, run = Nap(), Run("retry", attempts=3)
    run.fire("start")
    assert run.drive("retryable_fail", nap) == ["wait", "call"]
    assert nap.slept == [0.5] and run.state[0] == "calling"

    async def go():
        await run.adrive("retryable_fail", nap)
        return await run.adrive("final_fail", nap)

    assert asyncio.run(go()) == ["exhausted"]


def test_an_answer_the_executor_does_not_declare_is_refused():
    class Liar(CtxCalls):
        def run_sync(self, world, trace, commands):
            return ["nonsense"]

    with pytest.raises(UndeclaredAnswer):
        Driven(LINK, ctx_calls.table(Liar("E-FAKE", "fake"))).run(("no", "no"), "start", Layers())


def test_every_command_of_a_table_needs_an_executor_and_an_unknown_input_is_refused():
    with pytest.raises(UnservedCommand):
        serving([EXECUTOR], {*EXECUTOR.serves, "Do.fake.other"})
    with pytest.raises(LookupError, match="no executor serves .*Do.fake.open"):
        Driven(LINK, {})
    with pytest.raises(ValueError, match="never gives"):
        serving([EXECUTOR], {"Do.fake.open"})
    with pytest.raises(KeyError):
        _life().run(("no", "no"), "nothing_like_it", Layers())


def test_the_executor_of_a_group_serves_the_commands_its_files_declared_and_the_runtime_serves_the_host():
    assert set(EXECUTOR.serves) == {"Do.fake.open", "Do.fake.close", "Do.fake.ping"}
    assert {ex.name for ex in ctx_calls.HOST_TABLE.values()} == {"E-HOST", "E-CLOCK"}
    assert set(ctx_calls.HOST_TABLE) == {"Do." + n for n in groups.commands("host")} | {"Do.clock.wait"}
    assert Do("fake.open") == Do("fake.open") and Said("tick").input == "tick"
    with pytest.raises(ValueError, match="serve_group first"):
        CtxCalls("E-NOT-SERVED", "unserved_group")


def test_a_group_has_one_executor_and_an_executor_name_one_group():
    groups.serve_group("fake", "E-FAKE")  # again: the same pair is the same fact
    with pytest.raises(ValueError, match="served by E-FAKE, not E-OTHER"):
        groups.serve_group("fake", "E-OTHER")
    with pytest.raises(ValueError, match="already serves another group"):
        groups.serve_group("fake_two", "E-FAKE")
    with pytest.raises(ValueError, match="service of the policy set"):
        groups.serve_group("journal", "E-JOURNAL")


def test_the_executor_of_a_kernel_command_that_raises_still_raises():
    """A machine that does not take faults (the kernel) sees the error, not a message."""
    from mas.runtime.driver.loop import drive_sync
    from mas.runtime.driver.tables import Feed, Stepping

    class Boom(Executor):
        name, serves, answers = "E-BOOM", ("Do.fake.open", "Do.fake.close", "Do.fake.ping"), (Said,)

        def run_sync(self, world, trace, commands):
            raise RuntimeError("boom")

    class Plain:
        def __init__(self, inner):
            self.inner = inner

        def admit(self, world, msg):
            return self.inner.admit(world, msg)

        def step(self, world, trace, msg):
            return self.inner.step(world, trace, msg)

        def abandon(self, *a): ...

        def finish(self, *a): ...

    life = Driven(LINK, {k: Boom() for k in Boom.serves})
    with pytest.raises(RuntimeError, match="boom"):
        drive_sync(Feed(), Plain(Stepping(life, ("no", "no"), None, None)), (), life.table, "start")  # type: ignore[arg-type]


# ---- the files a plugin ships ------------------------------------------------------------------------------------


def _file(tmp_path: Path, text: str, name: str = "x") -> Path:
    path = tmp_path / f"{name}.machine.yaml"
    path.write_text((HERE / "fake_link.machine.yaml").read_text(encoding="utf-8").replace(*text.split("=>")))
    return path


def test_a_file_that_asks_for_a_group_nobody_serves_is_refused_at_load(tmp_path: Path):
    with pytest.raises(checks.CheckFailed, match="not registered.*no executor.*group 'nowhere'"):
        spec.load_file(_file(tmp_path, "fake.close=>nowhere.close"))


def test_an_effect_that_may_answer_what_the_table_has_no_input_for_is_refused_at_load(tmp_path: Path):
    with pytest.raises(UndeclaredAnswer, match="surprise"):
        spec.load_file(_file(tmp_path, "{effect: fake.ping, answers: []}=>{effect: fake.ping, answers: [surprise]}"))


def test_an_on_return_or_on_raise_that_names_no_input_is_refused_at_load(tmp_path: Path):
    with pytest.raises(ValueError, match="on_return names 'nothing'"):
        spec.load_file(_file(tmp_path, "on_return: opened=>on_return: nothing"))
    with pytest.raises(ValueError, match="on_raise names 'nothing'"):
        spec.load_file(_file(tmp_path, "on_raise: open_failed=>on_raise: nothing"))


def test_loading_a_file_registers_the_commands_of_a_served_group_as_outer_effects(tmp_path: Path):
    from mas.runtime.machines.effects import REGISTRY

    spec.load_file(_file(tmp_path, "fake.close=>fake.shut"))
    assert REGISTRY["fake.shut"].outer and REGISTRY["fake.shut"].contract == "fake.shut/v1"
    assert "fake.shut" in groups.commands("fake")


def test_a_machine_that_asks_for_a_command_nobody_serves_is_refused_at_load():
    machine = replace(spec.load("lock"), effects=(("x", "nowhere.thing", ()),))
    with pytest.raises(checks.CheckFailed, match="lock is refused at load.*not registered.*no executor"):
        checks.verify(machine)


def test_the_loaders_call_the_checks_and_every_machine_still_loads():
    for name in spec.NAMES:
        assert spec.load(name).name == name
    checks.verify_imports()
    from mas.runtime.machines.coupling import load_coupling

    assert load_coupling("host").name == "host"


def test_the_machines_the_libraries_ship_are_found_with_their_executors(tmp_path: Path, monkeypatch):
    """A library of ``mas.runtime.manifest_libraries`` ships ``*.machine.yaml`` anywhere under its package, and a
    ``machines`` module next to them that serves their groups: ``shipped()`` imports it before it reads the file."""
    import importlib.metadata

    lib = tmp_path / "fake_lib" / "peer"
    lib.mkdir(parents=True)
    (tmp_path / "fake_lib" / "__init__.py").write_text("")
    (lib / "__init__.py").write_text("")
    (lib / "machines.py").write_text(
        "from mas.runtime.machines.groups import serve_group\nserve_group('fake_shipped', 'E-FAKE-SHIPPED')\n"
    )
    text = (HERE / "fake_link.machine.yaml").read_text(encoding="utf-8").replace("fake.", "fake_shipped.")
    (lib / "link.machine.yaml").write_text(text.replace("name: fake_link", "name: fake_shipped_link"))
    entry = importlib.metadata.EntryPoint("fake", "fake_lib", "mas.runtime.manifest_libraries")
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group: [entry])
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(spec, "_shipped", None)
    try:
        assert [(p, f.name) for p, f in spec.shipped_files()] == [("fake_lib.peer", "link.machine.yaml")]
        assert set(spec.shipped()) == {"fake_shipped_link"}
        assert spec.machine_named("fake_shipped_link").name == "fake_shipped_link"
        assert groups.EXECUTOR_OF_GROUP["fake_shipped"] == "E-FAKE-SHIPPED"
    finally:
        for mod in [m for m in sys.modules if m.startswith("fake_lib")]:
            del sys.modules[mod]
        importlib.invalidate_caches()
