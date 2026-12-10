#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lab pipeline step conformance kit.

A pipeline step is one stage of an experiment's pipeline: the scheduler builds it from a name and a config, orders it
by its dependencies, gives it a resource slot, asks whether its outputs are already there, and runs it. The scheduler
trusts what every step declares before it runs: a type that names the step, a resource, a list of config keys it
reads, whether it may run beside process workers (a step that says nothing is not run there), and a builder that
keeps what it was given and shares nothing with a second step. This kit asks what the scheduler relies on, and does
not run ``execute``: that needs a run folder and the services of the step, which a generic check cannot supply. Steps
that need a config to be built say so with ``ValueError`` and are reported as not checked, never as passing.

Run it from the command line, ``mas-ctl verify --plugin step shell``, or in pytest::

    class TestMyStep(StepConformance):
        step_class = MyStep

The subject's ``make(name, config, **kw)`` builds the step.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import os
import signal
import socket
import sys
import tempfile
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mas.testkit.contracts.base import NotChecked, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class StepSubject:
    make: Callable[..., Any]
    name: str

    def build(self, config: dict | None = None, **kw: Any) -> Any:
        """Build the step; a step that refuses an empty config is not checked, whatever it is asked."""
        try:
            return self.make("kit-step", {} if config is None else config, **kw)
        except (ValueError, KeyError) as exc:
            raise NotChecked(f"{self.name} cannot be built from an empty config: {str(exc)[:80]}") from exc


@invariant("ST-01", "The step is a concrete PipelineStep whose execute and finish are coroutines.")
def _class(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.core import PipelineStep

    step = s.build()
    cls = type(step)
    assert isinstance(step, PipelineStep), f"{s.name}: {cls.__name__} is not a PipelineStep"
    assert not getattr(cls, "__abstractmethods__", None), f"{s.name}: abstract methods left: {cls.__abstractmethods__}"
    for method in ("execute", "finish"):
        assert asyncio.iscoroutinefunction(getattr(cls, method)), f"{s.name}: {method} is not a coroutine function"


@invariant("ST-02", "The type of the step is a text that is its own name, on the class and on the instance.")
def _type(s: StepSubject) -> None:
    step = s.build()
    kind = type(step).type
    assert isinstance(kind, str) and kind.strip(), f"{s.name}: the type is {kind!r}"
    assert kind != "base", f"{s.name}: the type was left as 'base'"
    assert kind == s.name, f"{s.name}: the class says its type is {kind!r}"
    assert step.type == kind, f"{s.name}: the instance says {step.type!r}"


@invariant("ST-03", "A builder keeps its name and config, leaves what it was given as it was, and shares no list.")
def _builds(s: StepSubject) -> None:
    config = {"persist": False, "nested": {"k": [1, 2]}}
    deps = ["a", "b"]
    given = copy.deepcopy((config, deps))
    try:
        step = s.make("named", config, depends_on=deps)
    except (ValueError, KeyError) as exc:
        raise NotChecked(f"{s.name} cannot be built from this config: {str(exc)[:80]}") from exc
    assert step.name == "named", f"{s.name}: the name became {step.name!r}"
    assert step.depends_on == ["a", "b"], f"{s.name}: depends_on became {step.depends_on!r}"
    assert (config, deps) == given, f"{s.name}: the builder changed what it was given: {(config, deps)}"
    one, two = s.build(), s.build()
    one.depends_on.append("leak")
    assert two.depends_on == [], f"{s.name}: two steps share their depends_on list: {two.depends_on}"
    assert one.ins == () and one.out == (), f"{s.name}: a new step reads {one.ins} and writes {one.out}"


@invariant("ST-04", "The concurrency is at least one, a resource may be chosen, and a default resource is a name.")
def _slots(s: StepSubject) -> None:
    for asked, want in ((0, 1), (-3, 1), (1, 1), (4, 4), (None, 1)):
        try:
            step = s.build(concurrency=asked)
        except TypeError as exc:
            raise NotChecked(f"{s.name} builds with no concurrency or resource argument: {str(exc)[:70]}") from exc
        assert step.concurrency == want, f"{s.name}: concurrency {asked!r} became {step.concurrency!r}, not {want}"
    default = s.build().resource
    assert isinstance(default, str) and default.strip(), f"{s.name}: the default resource is {default!r}"
    try:
        chosen = s.build(resource="gpu-kit").resource
    except TypeError as exc:
        raise NotChecked(f"{s.name} builds with no resource argument: {str(exc)[:70]}") from exc
    assert chosen == "gpu-kit", f"{s.name}: a resource asked for became {chosen!r}"


@invariant("ST-05", "The declared config keys are unique ConfigParam with a type, and a default of that type.")
def _params(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.core import ConfigParam

    cls = type(s.build())
    params = cls.PARAMS
    assert isinstance(params, list), f"{s.name}: PARAMS is a {type(params).__name__}"
    names = [p.name for p in params if isinstance(p, ConfigParam)]
    assert len(names) == len(params), f"{s.name}: PARAMS holds an entry that is not a ConfigParam"
    assert all(isinstance(n, str) and n.strip() for n in names), f"{s.name}: a key has no name: {names}"
    assert len(set(names)) == len(names), f"{s.name}: a key is declared twice: {names}"
    for p in params:
        assert isinstance(p.type, type), f"{s.name}.{p.name}: the type {p.type!r} is not a type"
        if not p.required and p.default is not None:
            assert isinstance(p.default, p.type) or (p.type is float and isinstance(p.default, int)), (
                f"{s.name}.{p.name}: the default {p.default!r} is not a {p.type.__name__}"
            )


@invariant("ST-06", "Whether the step persists is a bool, and the config key persist decides it either way.")
def _persist(s: StepSubject) -> None:
    base = s.build().is_persistent()
    assert base in (True, False), f"{s.name}: is_persistent answered {base!r}"
    assert s.build({"persist": True}).is_persistent() is True, f"{s.name}: persist true was not honoured"
    assert s.build({"persist": False}).is_persistent() is False, f"{s.name}: persist false was not honoured"
    assert s.build().is_persistent() == base, f"{s.name}: the answer moved after another step was built"


@invariant(
    "ST-07", "Asking whether the outputs exist answers a bool, writes nothing, and a missing folder is not an error."
)
def _outputs_exist(s: StepSubject) -> None:
    step = s.build()
    with tempfile.TemporaryDirectory(prefix="mas-kit-step-") as tmp:
        folder = Path(tmp)
        first = step.outputs_exist(folder)
        assert first in (True, False), f"{s.name}: outputs_exist answered {first!r}"
        assert not list(folder.iterdir()), f"{s.name}: outputs_exist wrote {[p.name for p in folder.iterdir()]}"
        assert step.outputs_exist(folder) == first, f"{s.name}: outputs_exist answered differently twice"
        gone = step.outputs_exist(folder / "never-made")
        assert gone in (True, False), f"{s.name}: outputs_exist of a missing folder answered {gone!r}"
        assert not (folder / "never-made").exists(), f"{s.name}: outputs_exist made the folder it was asked about"


@invariant(
    "ST-08",
    "The published artifacts are a list of (name, artifact) pairs for any out, the same each time, with no error.",
)
def _output_artifacts(s: StepSubject) -> None:
    step = s.build()
    for out in ((), ("results",), ("plot",), ("figure", "results"), ("metrics", "metrics")):
        step.out = out
        got = step.output_artifacts
        assert isinstance(got, list), f"{s.name}: out {out} gave a {type(got).__name__}"
        for item in got:
            assert isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str), (
                f"{s.name}: out {out} gave {item!r}, not a (name, artifact) pair"
            )
        assert [n for n, _ in step.output_artifacts] == [n for n, _ in got], f"{s.name}: two reads of out {out} differ"


@invariant("ST-09", "Folding an empty batch returns None, raises nothing and leaves the batch as it was.")
def _on_batch(s: StepSubject) -> None:
    step = s.build()
    ctx = SimpleNamespace(input=None, output=None, key=None, config={})
    batch: list = []
    try:
        got = step.on_batch(batch, ctx)
    except Exception as exc:  # noqa: BLE001 - the precise message names what was raised
        raise AssertionError(f"{s.name}: on_batch of an empty batch raised {type(exc).__name__}: {exc}") from exc
    assert got is None, f"{s.name}: on_batch answered {got!r}"
    assert batch == [], f"{s.name}: on_batch changed the batch it was given: {batch}"


@invariant("ST-10", "A step that declares worker_safe declares it as True or False.")
def _worker_safe(s: StepSubject) -> None:
    cls = type(s.build())
    declared = cls.declared_worker_safe()
    raw = next((vars(k)["worker_safe"] for k in cls.__mro__ if "worker_safe" in vars(k)), None)
    if declared is not None:
        declared = raw
    if declared is None:
        # The declaration is an opt in to process workers, nothing else reads it: the scheduler refuses an undeclared
        # step beside workers and runs it in the main process, so a step that is silent is safe, only not parallel.
        raise NotChecked(f"{s.name} declares no worker_safe, so it is never run in a process worker")
    assert declared is True or declared is False, f"{s.name}: worker_safe is {declared!r}, not True or False"


def _process_state() -> dict[str, Any]:
    """What a pipeline step must not change: the pipeline runs in the parent process, beside the runs it observes."""
    root = logging.getLogger()
    return {
        "environ": dict(os.environ),
        "cwd": os.getcwd(),
        "path": list(sys.path),
        "handlers": list(root.handlers),
        "level": root.level,
        "sigint": signal.getsignal(signal.SIGINT),
        "sigterm": signal.getsignal(signal.SIGTERM),
        "warnings": list(warnings.filters),
        "stdout": sys.stdout,
        "stderr": sys.stderr,
    }


@invariant(
    "ST-11",
    "Declared or not, a step built and asked its cheap questions leaves the process as it was, and no declaration "
    "reads as one.",
)
def _worker_safe_read(s: StepSubject) -> None:
    before = _process_state()
    try:
        step = s.build()
        with tempfile.TemporaryDirectory(prefix="mas-kit-step-") as tmp, contextlib.suppress(Exception):
            step.outputs_exist(Path(tmp))  # what these answer is for the other checks: here only what they touch
        with contextlib.suppress(Exception):
            step.on_batch([], SimpleNamespace(input=None, output=None, key=None, config={}))
        with contextlib.suppress(Exception):
            step.is_persistent()
            _ = step.output_artifacts
    finally:
        after = _process_state()
        changed = sorted(k for k in before if before[k] != after[k])
        if "environ" in changed:  # put it back: the next check starts from the process the caller had
            os.environ.clear()
            os.environ.update(before["environ"])
    assert not changed, f"{s.name}: building the step changed the process: {changed}"
    cls = type(step)
    raw = [vars(k)["worker_safe"] for k in cls.__mro__ if "worker_safe" in vars(k)]
    declared = cls.declared_worker_safe()
    if not raw:
        assert declared is None, f"{s.name}: no class declares worker_safe and the step reads as {declared!r}"
    else:
        assert declared is bool(raw[0]), f"{s.name}: the nearest declaration is {raw[0]!r}, read as {declared!r}"


_CONFIG_SAMPLE = {str: "x", int: 1, float: 1.0, bool: True, list: [], dict: {}}


@invariant(
    "ST-12",
    "Built from no config, from the declared keys at their defaults or from keys it does not know, a step is built "
    "or refuses with ValueError, nothing else.",
)
def _config_checked(s: StepSubject) -> None:
    try:
        params = list(type(s.build()).PARAMS)
    except NotChecked:
        params = []
    declared: dict[str, Any] = {}
    for p in params:
        sample = p.default if isinstance(p.default, p.type) else _CONFIG_SAMPLE.get(p.type)
        if sample is not None:
            declared[p.name] = copy.deepcopy(sample)
    configs = [{}, declared, {"x-unknown": 1, "zz_unknown": [1, {"a": None}]}, {**declared, "zz_unknown": "?"}]
    refused = 0
    for config in configs:
        given = copy.deepcopy(config)
        try:
            step = s.make("kit-step", config)
        except (ValueError, KeyError) as exc:
            refused += 1
            assert str(exc).strip(), f"{s.name}: a build refused {sorted(given)} with an empty message"
            continue
        except Exception as exc:  # noqa: BLE001 - the precise message names what was raised
            raise AssertionError(
                f"{s.name}: a build from {sorted(given)} raised {type(exc).__name__}: {str(exc)[:80]}, not ValueError"
            ) from exc
        assert step.name == "kit-step", f"{s.name}: the name became {step.name!r}"
        assert config == given, f"{s.name}: the builder changed the config {sorted(given)}: {config}"
    if refused == len(configs):
        raise NotChecked(f"{s.name} refuses every config the kit can build, so no step was made from one")


@invariant(
    "ST-13",
    "A step the pipeline builds from its YAML (name, config, depends_on, phase, resource, concurrency, in, out) "
    "keeps each of them.",
)
def _builder_signature(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.core import PipelineStep

    cls = type(s.build())
    if "<locals>" in cls.__qualname__:
        raise NotChecked(f"{s.name}: {cls.__qualname__} cannot be named by a class path")
    data = {
        "type": f"{cls.__module__}:{cls.__qualname__}",
        "name": "yaml-built",
        "config": {"k": 1},
        "depends_on": ["a", "b"],
        "phase": "pre",
        "concurrency": 3,
        "resource": "gpu-kit",
        "in": ["upstream"],
        "out": ["results"],
        "realtime": False,
    }
    given = copy.deepcopy(data)
    try:
        step = PipelineStep.from_dict(data)
    except (ValueError, KeyError) as exc:
        raise NotChecked(f"{s.name} cannot be built from this config: {str(exc)[:80]}") from exc
    except TypeError as exc:
        raise AssertionError(f"{s.name}: the pipeline cannot build it with name, config, depends_on: {exc}") from exc
    assert data == given, f"{s.name}: the pipeline changed the YAML it built from: {data}"
    assert isinstance(step, cls), f"{s.name}: the pipeline built a {type(step).__name__}"
    assert step.name == "yaml-built", f"{s.name}: the name became {step.name!r}"
    assert step.depends_on == ["a", "b"], f"{s.name}: depends_on became {step.depends_on!r}"
    assert step.config == {"k": 1}, f"{s.name}: the config became {step.config!r}"
    assert step.phase == "pre", f"{s.name}: the phase became {step.phase!r}"
    assert step.concurrency == 3, f"{s.name}: the concurrency became {step.concurrency!r}"
    assert step.resource == "gpu-kit", f"{s.name}: the resource became {step.resource!r}"
    assert tuple(step.ins) == ("upstream",) and tuple(step.out) == ("results",), (
        f"{s.name}: in and out became {step.ins} and {step.out}"
    )
    assert step.realtime is False, f"{s.name}: realtime became {step.realtime!r}"


_RECORDS = [
    {},
    {"kind": "tool_call", "name": "x", "run_id": "r1"},
    {"kind": "mas_call_end", "run_id": "r1"},
    {"kind": 5, "run_id": None, "payload": [1, {"a": None}]},
    {"kind": "custom.kit.raw", "path": "p", "content": "c", "ts": "not-a-time"},
    {"kind": None, "agent": {"nested": True}, "tokens": "many"},
]


@invariant(
    "ST-14",
    "A step that folds batches takes any batch of event records without raising, answers None and leaves it as it was.",
)
def _realtime_fold(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.core import PipelineStep

    step = s.build()
    if type(step).on_batch is PipelineStep.on_batch:
        raise NotChecked(f"{s.name} does not fold batches: on_batch is the no-op of PipelineStep")
    ctx = SimpleNamespace(input=None, output=None, key=None, config={}, run_id="kit-run", data={}, records=[])
    for size in (1, 3, len(_RECORDS)):
        batch = copy.deepcopy(_RECORDS[:size])
        given = copy.deepcopy(batch)
        try:
            got = step.on_batch(batch, ctx)
        except Exception as exc:  # noqa: BLE001 - the precise message names what was raised
            raise AssertionError(f"{s.name}: on_batch of {size} records raised {type(exc).__name__}: {exc}") from exc
        assert got is None, f"{s.name}: on_batch answered {got!r}"
        assert batch == given, f"{s.name}: on_batch changed the batch it was given: {batch}"
    for record in _RECORDS:  # the same records one by one, after the batch: the fold is not left in a state it refuses
        step.on_batch([copy.deepcopy(record)], ctx)
    step.on_batch([], ctx)


_PROGRAMMING_ERRORS = (TypeError, AttributeError, NameError, IndexError, ZeroDivisionError, AssertionError)
"""What a step that is only handed the wrong config must never raise: these are defects, not refusals."""

_LOCAL = {"127.0.0.1", "::1", "localhost", ""}


@contextlib.contextmanager
def _no_network(seen: list[str]):
    """Refuse every connection that leaves the machine, and say which were tried."""
    real = (socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo)

    def host_of(addr: Any) -> str:
        return str(addr[0]) if isinstance(addr, tuple) and addr else str(addr)

    def connect(self: Any, addr: Any) -> None:
        if self.family != socket.AF_UNIX and host_of(addr) not in _LOCAL:
            seen.append(host_of(addr))
            raise OSError(f"the kit refuses a connection to {host_of(addr)}")
        return real[0](self, addr)

    def connect_ex(self: Any, addr: Any) -> int:
        if self.family != socket.AF_UNIX and host_of(addr) not in _LOCAL:
            seen.append(host_of(addr))
            return 111
        return real[1](self, addr)

    def getaddrinfo(host: Any, *a: Any, **k: Any) -> Any:
        if str(host or "") not in _LOCAL:
            seen.append(str(host))
            raise socket.gaierror(f"the kit refuses to resolve {host}")
        return real[2](host, *a, **k)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo  # type: ignore[assignment,method-assign]
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = real  # type: ignore[assignment,method-assign]


class _Sandbox:
    """A run folder, a cache and a working directory of their own, with whatever input the step is declared to read."""

    def __init__(self, files: dict[str, str]) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mas-kit-exec-")
        self.base = Path(self.tmp.name).resolve()
        self.out, self.cwd = self.base / "out", self.base / "cwd"
        self.out.mkdir()
        self.cwd.mkdir()
        for rel, text in files.items():
            (self.out / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.out / rel).write_text(text, encoding="utf-8")

    def tree(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.base)): p.read_bytes() for p in sorted(self.base.rglob("*")) if p.is_file()}

    def context(self, step: Any, template_vars: dict) -> Any:
        from mas.lab.benchmark.pipeline.cache import CacheManager
        from mas.lab.benchmark.pipeline.core import Pipeline
        from mas.lab.benchmark.pipeline.executor import ExecutionContext
        from mas.lab.benchmark.pipeline.models import PipelineConfig

        return ExecutionContext(
            pipeline=Pipeline(PipelineConfig(name="kit"), [step]),
            output_dir=self.out,
            cache_manager=CacheManager(self.base / "cache"),
            template_vars=template_vars,
        )


def _said(out: Any, sandbox: _Sandbox) -> str:
    """The output as text, with the sandbox's own path taken out so two sandboxes compare."""
    data = {"data": out.data, "files": [str(f) for f in out.files], "warnings": list(out.warnings)}
    return json.dumps(data, sort_keys=True, default=str).replace(str(sandbox.base), "<sandbox>")


@invariant(
    "ST-15",
    "Run in a sandbox with no network, execute (given the input the step declares it reads) returns a StepOutput "
    "within seconds, touches nothing outside its run folder and cache, leaves the process, its config and its "
    "inputs as they were, reaches no host, and run again on its own output says the same.",
)
def _execute_hermetic(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.models import StepOutput
    from mas.testkit.mocks.identity import bound_secrets

    probe = s.build()
    cls = type(probe)
    declared = getattr(cls, "KIT_EXECUTE", None)
    spec = {"config": {}, "files": {}, "template_vars": {}, "secrets": {}, **(declared or {})}

    def make() -> Any:
        try:
            return s.make("kit-step", copy.deepcopy(spec["config"]))
        except (ValueError, KeyError) as exc:
            raise NotChecked(f"{s.name} refuses its KIT_EXECUTE config: {str(exc)[:80]}") from exc

    sandbox = _Sandbox(spec["files"])
    try:
        step = make()
        template_vars = copy.deepcopy(spec["template_vars"])
        ctx = sandbox.context(step, template_vars)
        config_before = copy.deepcopy(step.config)
        before_tree, before_process = sandbox.tree(), _process_state()
        seen: list[str] = []
        cwd = os.getcwd()
        os.chdir(sandbox.cwd)
        try:
            with _no_network(seen), bound_secrets(spec.get("secrets", {})):
                try:
                    first = asyncio.run(asyncio.wait_for(step.execute(ctx), 20))
                except _PROGRAMMING_ERRORS as exc:
                    raise AssertionError(
                        f"{s.name}: execute crashed with {type(exc).__name__}: {str(exc)[:90]}"
                        f"{'' if declared else ' (given an empty config)'}"
                    ) from exc
                except (TimeoutError, asyncio.TimeoutError):
                    raise AssertionError(f"{s.name}: execute took more than 20s in an empty sandbox") from None
                except Exception as exc:
                    if seen:
                        raise AssertionError(f"{s.name}: execute tried to reach {seen[0]!r}") from exc
                    if declared:
                        raise AssertionError(
                            f"{s.name}: execute refused its own KIT_EXECUTE input with {type(exc).__name__}: {str(exc)[:90]}"  # noqa: E501
                        ) from exc
                    raise NotChecked(
                        f"{s.name} needs config or input to run ({type(exc).__name__}: {str(exc)[:60]}): "
                        "declare KIT_EXECUTE"
                    ) from exc
                first_tree = sandbox.tree()
                after_first_warnings = _process_state()["warnings"]
                second = asyncio.run(asyncio.wait_for(step.execute(ctx), 20))
        finally:
            os.chdir(cwd)
        after_process = _process_state()
        # the first run may import libraries that add warning filters: only a second run that adds more is the step's
        changed = sorted(k for k in before_process if k != "warnings" and before_process[k] != after_process[k])
        if after_process["warnings"] != after_first_warnings:
            changed.append("warnings")
        if "environ" in changed:
            os.environ.clear()
            os.environ.update(before_process["environ"])
        assert not seen, f"{s.name}: execute tried to reach {seen[0]!r}"
        assert not changed, f"{s.name}: execute changed the process: {changed}"
        assert isinstance(first, StepOutput), f"{s.name}: execute returned a {type(first).__name__}, not a StepOutput"
        assert isinstance(first.data, dict) and isinstance(first.files, list), f"{s.name}: data or files of wrong type"
        assert all(isinstance(w, str) for w in first.warnings), f"{s.name}: a warning that is not text"
        stray = sorted(
            k
            for k in set(before_tree) | set(first_tree)
            if before_tree.get(k) != first_tree.get(k) and not k.startswith(("out/", "cache/"))
        )
        assert not stray, f"{s.name}: execute wrote outside its run folder and cache: {stray[:3]}"
        assert step.config == config_before, f"{s.name}: execute changed its own config"
        assert template_vars == spec["template_vars"], f"{s.name}: execute changed the template variables"
        for rel, text in spec["files"].items():
            assert (sandbox.out / rel).read_text(encoding="utf-8") == text, f"{s.name}: execute changed its input {rel}"
        assert _said(first, sandbox) == _said(second, sandbox), f"{s.name}: run again it said something else"
        assert sandbox.tree().keys() == first_tree.keys(), f"{s.name}: run again it left other files"
    finally:
        sandbox.tmp.cleanup()


def subject_for(cls: type, plugin_name: str, params: dict) -> StepSubject:
    """The subject of a registered step: it is built from a name and a config, ``params`` are not a constructor's."""
    return StepSubject(lambda n, c, **k: cls(n, c, **k), plugin_name)


def run_invariants(subject: StepSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class StepConformance:
    """Pytest mixin: subclass it, set ``step_class``, and every invariant runs as a test."""

    step_class: type | None = None
    step_name: str | None = None

    def make_step(self, name: str, config: dict, **kw: Any):
        assert self.step_class is not None, "set step_class or override make_step"
        return self.step_class(name, config, **kw)

    def _subject(self) -> StepSubject:
        return StepSubject(self.make_step, self.step_name or getattr(self.step_class, "type", "step"))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except NotChecked:
            pytest.skip("not applicable")
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
