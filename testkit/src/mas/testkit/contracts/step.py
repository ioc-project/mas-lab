#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lab pipeline step conformance kit.

A pipeline step is one stage of an experiment's pipeline: the scheduler builds it from a name and a config, orders it
by its dependencies, gives it a resource slot, asks whether its outputs are already there, and runs it. The scheduler
trusts what every step declares before it runs: a type that names the step, a resource, a list of config keys it
reads, whether it may run beside process workers (a step that says nothing is not run there), and a builder that
keeps what it was given and shares nothing with a second step. This kit asks what the scheduler relies on, and runs
``execute`` in a sandbox on the input the step declares (``KIT_EXECUTE``). A step that needs a config to be built is
given the keys it needs (``base``); one the kit cannot build fails, it is not excused. What a step declares decides what
is asked of it: ``worker_safe`` (it may run beside process workers) and an ``on_batch`` that folds event batches.

Run it from the command line, ``mas-ctl verify --plugin step shell``, or in pytest::

    class TestMyStep(StepConformance):
        step_class = MyStep

The subject's ``make(name, config, **kw)`` builds the step.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import importlib
import inspect
import json
import logging
import os
import re
import signal
import socket
import sys
import tempfile
import types
import uuid
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()


@dataclass
class StepSubject:
    make: Callable[..., Any]
    name: str
    base: dict[str, Any] = field(default_factory=dict)
    """The keys the step needs to be built at all; ``make`` adds them to every config it is given."""

    def build(self, config: dict | None = None, **kw: Any) -> Any:
        """Build the step; one that refuses the config the kit knows for it fails, whatever it is asked."""
        try:
            return self.make("kit-step", {} if config is None else config, **kw)
        except (ValueError, KeyError) as exc:
            raise AssertionError(
                f"{self.name} cannot be built from the config the kit knows for it ({str(exc)[:80]}): "
                "give the keys it needs (REGISTERED_CONFIG)"
            ) from exc


def declared(subject: StepSubject) -> set[str]:
    """The optional features the step class declares: ``worker_safe``, an ``on_batch`` that folds batches."""
    from mas.lab.benchmark.pipeline.core import PipelineStep

    try:
        cls = type(subject.build())
    except AssertionError:
        return set()  # every invariant that builds it says why it cannot be built
    features = set()
    if any("worker_safe" in vars(k) for k in cls.__mro__):
        features.add("worker_safe")
    if cls.on_batch is not PipelineStep.on_batch:
        features.add("batch_fold")
    return features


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
        raise AssertionError(f"{s.name} refused a config of persist and a nested map: {str(exc)[:80]}") from exc
    assert step.name == "named", f"{s.name}: the name became {step.name!r}"
    assert step.depends_on == ["a", "b"], f"{s.name}: depends_on became {step.depends_on!r}"
    assert (config, deps) == given, f"{s.name}: the builder changed what it was given: {(config, deps)}"
    one, two = s.build(), s.build()
    one.depends_on.append("leak")
    assert two.depends_on == [], f"{s.name}: two steps share their depends_on list: {two.depends_on}"
    assert one.ins == () and one.out == (), f"{s.name}: a new step reads {one.ins} and writes {one.out}"


@invariant(
    "ST-04",
    "The concurrency is at least one, a resource may be chosen, and a default resource is a name. A builder that "
    "takes no concurrency or resource argument is given them by the pipeline after it is built "
    "(PipelineStep.from_dict), so only the default resource is asked of it.",
)
def _slots(s: StepSubject) -> None:
    takes = _constructor_keywords(type(s.build()))
    if "concurrency" in takes:
        for asked, want in ((0, 1), (-3, 1), (1, 1), (4, 4), (None, 1)):
            step = s.build(concurrency=asked)
            assert step.concurrency == want, f"{s.name}: concurrency {asked!r} became {step.concurrency!r}, not {want}"
    default = s.build().resource
    assert isinstance(default, str) and default.strip(), f"{s.name}: the default resource is {default!r}"
    if "resource" in takes:
        chosen = s.build(resource="gpu-kit").resource
        assert chosen == "gpu-kit", f"{s.name}: a resource asked for became {chosen!r}"


def _constructor_keywords(cls: type) -> set[str]:
    """The keyword arguments the constructor of ``cls`` accepts (all of them when it takes ``**kwargs``)."""
    params = inspect.signature(cls.__init__).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return {"concurrency", "resource"}
    return {n for n in params if n in ("concurrency", "resource")}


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
    declared = raw  # a step that declares it: the declaration is an opt in to process workers, nothing else reads it
    assert declared is True or declared is False, f"{s.name}: worker_safe is {declared!r}, not True or False"


def _inside(path: str, root: Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to(root)
    except OSError:
        return False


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
    params = list(type(s.build()).PARAMS)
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
    assert refused < len(configs), f"{s.name} refuses every config the kit can build, so no step was made from one"


@invariant(
    "ST-13",
    "A step the pipeline builds from its YAML (name, config, depends_on, phase, resource, concurrency, in, out) "
    "keeps each of them.",
)
def _builder_signature(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.core import PipelineStep

    cls = type(s.build())
    module, qualname = cls.__module__, cls.__qualname__
    installed = None
    if "<locals>" in qualname:  # a class made inside a function has no path: give it one in a module of its own
        installed = types.ModuleType(f"mas_kit_step_{uuid.uuid4().hex}")
        installed.KitStep = cls  # type: ignore[attr-defined]
        sys.modules[installed.__name__] = installed
        module, qualname = installed.__name__, "KitStep"
    data = {
        "type": f"{module}:{qualname}",
        "name": "yaml-built",
        "config": {**s.base, "persist": False},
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
        raise AssertionError(f"{s.name}: the pipeline cannot build it from the config {data['config']}: {exc}") from exc
    except TypeError as exc:
        raise AssertionError(f"{s.name}: the pipeline cannot build it with name, config, depends_on: {exc}") from exc
    finally:
        if installed is not None:
            sys.modules.pop(installed.__name__, None)
    assert data == given, f"{s.name}: the pipeline changed the YAML it built from: {data}"
    assert isinstance(step, cls), f"{s.name}: the pipeline built a {type(step).__name__}"
    assert step.name == "yaml-built", f"{s.name}: the name became {step.name!r}"
    assert step.depends_on == ["a", "b"], f"{s.name}: depends_on became {step.depends_on!r}"
    assert step.config == {**s.base, "persist": False}, f"{s.name}: the config became {step.config!r}"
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
    step = s.build()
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

    def fill(self, value: Any) -> Any:
        """``value`` with ``{out}`` and ``{cwd}`` in its texts taken for this sandbox's folders."""
        if isinstance(value, str):
            return value.replace("{out}", str(self.out)).replace("{cwd}", str(self.cwd))
        if isinstance(value, list):
            return [self.fill(v) for v in value]
        if isinstance(value, dict):
            return {k: self.fill(v) for k, v in value.items()}
        return value

    def context(
        self, step: Any, template_vars: dict, upstream: dict[str, dict] | None = None, scope: Any = None
    ) -> Any:
        from mas.lab.benchmark.pipeline.cache import CacheManager
        from mas.lab.benchmark.pipeline.core import Pipeline, PipelineStep
        from mas.lab.benchmark.pipeline.executor import ExecutionContext, ScopeContext
        from mas.lab.benchmark.pipeline.models import PipelineConfig, StepOutput

        class Upstream(PipelineStep):
            """A step the one under test depends on, with the output it is said to have produced."""

            async def execute(self, ctx: Any) -> StepOutput:
                return StepOutput()

        steps, outputs = [], {}
        for name, said in (upstream or {}).items():
            before = Upstream(name, {})
            before.type = said.get("type", "kit-upstream")
            data = said.get("data") or {}
            outputs[name] = StepOutput(
                data=data(self) if callable(data) else dict(data), metadata=said.get("metadata", {})
            )
            steps.append(before)
        step.depends_on = list(outputs)
        return ExecutionContext(
            pipeline=Pipeline(PipelineConfig(name="kit"), [step, *steps], config_path=self.out / "pipeline.yaml"),
            output_dir=self.out,
            cache_manager=CacheManager(self.base / "cache"),
            template_vars=template_vars,
            step_outputs=outputs,
            scope_context=ScopeContext(**(scope or {})),
        )


def _upstream_text(ctx: Any) -> dict[str, str]:
    """What each step the one under test depends on produced, as text (an address is not what a step said)."""
    return {
        name: re.sub(
            r" at 0x[0-9a-f]+", "", json.dumps({"data": out.data, "meta": out.metadata}, sort_keys=True, default=str)
        )
        for name, out in ctx.step_outputs.items()
    }


def _said(out: Any, sandbox: _Sandbox) -> str:
    """The output as text, with the sandbox's own path taken out so two sandboxes compare."""
    data = {"data": out.data, "files": [str(f) for f in out.files], "warnings": list(out.warnings)}
    text = json.dumps(data, sort_keys=True, default=str).replace(str(sandbox.base), "<sandbox>")
    return re.sub(r" at 0x[0-9a-f]+", "", text)  # the address of an object is not what it said


@invariant(
    "ST-15",
    "Run in a sandbox with no network, execute (given the input the step declares it reads) returns a StepOutput "
    "within seconds, touches nothing outside its run folder and cache, leaves the process, its config, its "
    "inputs and what the steps it depends on produced as they were, reaches no host, and run again on its own "
    "output says the same.",
)
def _execute_hermetic(s: StepSubject) -> None:
    from mas.lab.benchmark.pipeline.models import StepOutput
    from mas.testkit.mocks.identity import bound_secrets

    probe = s.build()
    cls = type(probe)
    declared = getattr(cls, "KIT_EXECUTE", None) or REGISTERED_EXECUTE.get(s.name)
    spec = {"config": {}, "files": {}, "template_vars": {}, "secrets": {}, "upstream": {}, **(declared or {})}

    sandbox = _Sandbox(spec["files"])

    def make() -> Any:
        try:
            return s.make("kit-step", sandbox.fill(copy.deepcopy(spec["config"])))
        except (ValueError, KeyError) as exc:
            raise AssertionError(f"{s.name} refuses its KIT_EXECUTE config: {str(exc)[:80]}") from exc

    try:
        if spec.get("setup"):
            try:
                spec["setup"](sandbox)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(
                    f"the kit could not make the input of {s.name}: {type(exc).__name__}: {exc}"
                ) from exc
        step = make()
        template_vars = sandbox.fill(copy.deepcopy(spec["template_vars"]))
        ctx = sandbox.context(step, template_vars, spec["upstream"], spec.get("scope"))
        config_before = copy.deepcopy(step.config)
        upstream_before = _upstream_text(ctx)
        if spec.get("warm"):
            # a library the step imports changes the process when it is first imported (a path, a filter): not the step
            with contextlib.ExitStack() as stack:
                if spec.get("around"):
                    stack.enter_context(spec["around"](sandbox))
                for module in spec["warm"]:
                    with contextlib.suppress(Exception):
                        importlib.import_module(module)
        before_tree, before_process = sandbox.tree(), _process_state()
        made = {k.removeprefix("out/"): v for k, v in before_tree.items() if k.startswith("out/")}
        seen: list[str] = []
        cwd = os.getcwd()
        os.chdir(sandbox.cwd)
        try:

            def once() -> Any:
                """One run, in a world of its own: what a run does to its control or its clock stays in that run."""
                with contextlib.ExitStack() as stack:
                    if spec.get("world"):
                        stack.enter_context(_world(sandbox))
                    if spec.get("around"):
                        stack.enter_context(spec["around"](sandbox))
                    return asyncio.run(asyncio.wait_for(step.execute(ctx), 20))

            with _no_network(seen), bound_secrets(spec.get("secrets", {})), _host_installed():
                try:
                    first = once()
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
                    raise AssertionError(
                        f"{s.name} needs config or input to run ({type(exc).__name__}: {str(exc)[:60]}): "
                        "declare KIT_EXECUTE"
                    ) from exc
                first_tree = sandbox.tree()
                after_first_warnings = _process_state()["warnings"]
                second = once()
        finally:
            os.chdir(cwd)
        after_process = _process_state()
        # A step declared to register the lab folder it is handed (``imports_lab``, as inject_lab_libraries does) puts
        # that folder on the import path: the kit takes it off again, so runs do not pile entries into the process.
        # Any other change of the path is the step's change of the process.
        if spec.get("imports_lab"):
            mine = Path(sandbox.tmp.name).resolve()
            ours = [p for p in after_process["path"] if p not in before_process["path"] and _inside(p, mine)]
            for entry in ours:
                sys.path.remove(entry)
            after_process["path"] = [p for p in after_process["path"] if p not in ours]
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
        assert _upstream_text(ctx) == upstream_before, f"{s.name}: execute changed what a step it depends on produced"
        assert template_vars == sandbox.fill(spec["template_vars"]), f"{s.name}: execute changed the template variables"
        for rel, text in made.items():
            assert (sandbox.out / rel).read_bytes() == text, f"{s.name}: execute changed its input {rel}"
        assert _said(first, sandbox) == _said(second, sandbox), f"{s.name}: run again it said something else"
        assert sandbox.tree().keys() == first_tree.keys(), f"{s.name}: run again it left other files"
    finally:
        sandbox.tmp.cleanup()


# ---- what a registered step is run on ---------------------------------------------------------------------
#
# A step reads a run folder, an upstream step, a control over the run it is part of, or a server. The kit makes each
# of them small and fake, in the sandbox of the run: no network beyond a loopback server, nothing downloaded. A
# step says what it needs with ``KIT_EXECUTE`` on its class; the steps the lab ships are described here, by name.
#
# Keys of a description (every one is optional): ``config`` (the strings ``{out}``, ``{cwd}`` in it are the sandbox
# folders), ``files`` (name -> text, written under the run folder), ``setup`` (``f(sandbox)`` writes more), ``upstream``
# (name -> ``{"type": ..., "data": f(sandbox) -> dict}``: a step it depends on, and what it produced), ``world`` (a
# fake control over the run, a fake fixture and a loopback server for the environment steps), ``around`` (``f(sandbox)``
# returns a context manager that sets up what the step reaches: a server, a client, a registry), ``scope`` (the run
# the pipeline is in), ``template_vars`` and ``secrets``.

_APP = {"run_id": "kit-run", "session_id": "kit-run", "app_name": "kit", "mas_id": "kit"}
_T0 = 1704067200.0


def _kit_events() -> list[dict[str, Any]]:
    """One agent that thinks, calls a tool and answers: the events of a small run, as the runtime writes them."""

    def ev(kind: str, at: float, **kw: Any) -> dict[str, Any]:
        return {"kind": kind, "timestamp": _T0 + at, **_APP, **kw}

    agent = {"agent_id": "planner", "parent_call_id": "call-mas-1"}
    llm = {"agent_id": "planner", "parent_call_id": "call-agent-1", "call_id": "call-llm-1"}
    tool = {"agent_id": "planner", "parent_call_id": "call-agent-1", "call_id": "call-tool-1"}
    return [
        ev("mas_call_start", -0.1, call_id="call-mas-1", agent_id="mas"),
        ev("execution_start", 0.0, call_id="call-agent-1", input="plan a trip", state_out="call-agent-1#0", **agent)
        | {"state_out_content": "task for planner"},
        ev("llm_call_start", 0.5, model="gpt-4", state_in="call-agent-1#0", state_out="call-agent-1#1", **llm)
        | {"state_in_content": "task for planner"},
        ev("llm_call_end", 1.0, status="success", response={"content": "search flights"}, **llm)
        | {"state_in": "call-agent-1#0", "state_out": "call-agent-1#1", "state_out_content": "llm_call result"},
        ev("tool_call_start", 1.2, tool_name="search_flights", state_in="call-agent-1#1", **tool)
        | {"state_out": "call-agent-1#2", "state_in_content": "llm_call result"},
        ev("tool_call_end", 1.8, tool_name="search_flights", status="success", result={"ok": True}, **tool)
        | {"state_in": "call-agent-1#1", "state_out": "call-agent-1#2", "state_out_content": "done"},
        ev("execution_end", 2.0, call_id="call-agent-1", status="success", output="done", **agent)
        | {"state_in": "call-agent-1#2", "state_out": "call-agent-1#2", "state_in_content": "done"},
        ev("governance_checked", 1.1, agent_id="planner", hook="pre_tool", plugin="sample"),
        ev("mas_call_end", 2.1, call_id="call-mas-1", agent_id="mas", status="success")
        | {"state_in": "call-agent-1#0", "state_out": "call-agent-1#2", "state_out_content": "done"},
    ]


def _jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def _write(sandbox: "_Sandbox", rel: str, text: str) -> Path:
    path = sandbox.out / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _with_events(sandbox: "_Sandbox") -> None:
    _write(sandbox, "traces/events.jsonl", _jsonl(_kit_events()))


def _with_spans(sandbox: "_Sandbox") -> None:
    """``otel_sdk_spans.jsonl`` of the events, by the converter the lab ships."""
    from mas.library.telemetry.steps.convert import run_convert

    _with_events(sandbox)
    run_convert(sandbox.out / "traces" / "events.jsonl", output_dir=sandbox.out, output_filename="otel_sdk_spans.jsonl")


def _with_kg(sandbox: "_Sandbox") -> None:
    """``kg.jsonld`` and ``kg.json`` of the events, by the normalizer the lab ships."""
    from mas.library.kg.steps.normalize import run_normalize

    _with_events(sandbox)
    run_normalize(sandbox.out / "traces" / "events.jsonl", run_id="kit-run", output_dir=sandbox.out)
    _write(sandbox, "kg.json", (sandbox.out / "kg.jsonld").read_text(encoding="utf-8"))


def _with_spans_and_kg(sandbox: "_Sandbox") -> None:
    _with_spans(sandbox)
    _with_kg(sandbox)


_DATASET = (
    "apiVersion: lab/v1\nkind: Dataset\nmetadata: {name: kit}\nspec:\n  items:\n    - {id: q1, inputs: {user: hello}}\n"
)
_AGENT = "kind: Agent\nmetadata: {name: kit}\n"
_EXPERIMENT = (
    "experiment:\n  name: kit\n  application:\n    manifest: ./mas.yaml\n  scenarios:\n    - id: s1\n    - id: s2\n"
    "  dataset:\n    path: ./dataset.yaml\n  run:\n    n_runs: 1\n"
)
_CSV_A = "scenario,item_id,run_idx,metric,value\ns1,1,0,m,0.5\ns2,1,0,m,0.7\n"
_CSV_B = "scenario,item_id,run_idx,latency\ns1,1,0,1.5\ns2,1,0,2.5\n"


def _experiment_files(sandbox: "_Sandbox") -> None:
    _write(sandbox, "experiment.yaml", _EXPERIMENT)
    _write(sandbox, "dataset.yaml", _DATASET)
    _write(sandbox, "mas.yaml", _AGENT)


def _with_metrics(sandbox: "_Sandbox") -> None:
    from mas.library.eval.mce.runner import build_metrics_document

    doc = build_metrics_document(item_id="1", scenario="s1", session_scores={"goal_success_rate": {"value": 0.5}})
    _write(sandbox, "run/metrics.json", json.dumps(doc, sort_keys=True))
    _write(sandbox, "run/run_info.json", json.dumps({"elapsed_ms": 1500, "model": "kit", "status": "ok"}))


def _with_trajectories(sandbox: "_Sandbox") -> None:
    for side in ("base", "cand"):
        _write(sandbox, f"{side}/a/trajectory.json", json.dumps({"events": _kit_events()[: 4 + (side == "cand")]}))


def _dataset(sandbox: "_Sandbox") -> Any:
    from mas.lab.benchmark import Dataset

    return Dataset.from_yaml(sandbox.out / "dataset.yaml")


def _with_store(sandbox: "_Sandbox") -> None:
    """A filesystem store that holds the events (what ``serialize`` writes and ``deserialize`` reads)."""
    from mas.lab.benchmark.codecs import get_codec
    from mas.lab.infra.datastore import DatastoreSpec

    codec = get_codec("events", "filesystem")(DatastoreSpec(type="filesystem", path=str(sandbox.out / "store")))
    codec.encode(_kit_events())


@contextlib.contextmanager
def _server(rows: list[dict] | None = None):
    from mas.testkit.contracts.codec import FakeServer

    server = FakeServer(rows or [])
    try:
        yield server
    finally:
        server.stop()


def _clickhouse(rows: list[dict]):
    """A ClickHouse on a loopback port, and the host values that point the lab at it."""
    from mas.runtime import hostenv

    @contextlib.contextmanager
    def around(sandbox: "_Sandbox"):
        with _server(rows) as server:
            port = server.url.rsplit(":", 1)[1]
            with hostenv.overlay({"CLICKHOUSE_HOST": "127.0.0.1", "CLICKHOUSE_PORT": port}):
                yield

    return around


def _span_rows() -> list[dict]:
    from mas.testkit.contracts.codec import _row, _sdk_spans

    return [_row(span) for span in _sdk_spans(5)]


class _FakeFixtures:
    """The fixture registry of a run with one fixture, ``kit-fixture``, served from a loopback port."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.restarted: list[str] = []
        self.emit = None

    def _known(self, name: str) -> None:
        if name != "kit-fixture":
            raise KeyError(f"unknown fixture {name!r}")

    def url(self, name: str, **_kw: Any) -> str:
        self._known(name)
        return self.server.url

    def port(self, name: str, **_kw: Any) -> int:
        self._known(name)
        return int(self.server.url.rsplit(":", 1)[1])

    def host(self, name: str, **_kw: Any) -> str:
        self._known(name)
        return "127.0.0.1"

    def has(self, name: str, **_kw: Any) -> bool:
        return name == "kit-fixture"

    def push_clock(self, now_s: float, **_kw: Any) -> None:
        return None

    def restart(self, name: str, **_kw: Any) -> Any:
        self._known(name)
        self.restarted.append(name)

    def stop(self, name: str, **_kw: Any) -> None:
        self._known(name)


class _FakeControl:
    """The control a run exposes to its environment: it answers, and keeps what it was asked."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def _call(self, name: str, *a: Any, **kw: Any) -> dict[str, Any]:
        self.calls.append((name, a, kw))
        return {"ok": True}

    def steer(self, *a: Any, **kw: Any) -> dict:
        return self._call("steer", *a, **kw)

    def enqueue_input(self, *a: Any, **kw: Any) -> dict:
        return self._call("enqueue_input", *a, **kw)

    def pause(self, *a: Any, **kw: Any) -> dict:
        return self._call("pause", *a, **kw)

    def resume(self, *a: Any, **kw: Any) -> dict:
        return self._call("resume", *a, **kw)

    def snapshot(self, *a: Any, **kw: Any) -> dict:
        return self._call("snapshot", *a, **kw)

    def persist(self, *a: Any, **kw: Any) -> dict:
        return self._call("persist", *a, **kw)

    def cancel_inflight(self, *a: Any, **kw: Any) -> bool:
        self._call("cancel_inflight", *a, **kw)
        return True

    def disable_tool(self, *a: Any, **kw: Any) -> dict:
        return self._call("disable_tool", *a, **kw)

    def enable_tool(self, *a: Any, **kw: Any) -> dict:
        return self._call("enable_tool", *a, **kw)


@contextlib.contextmanager
def _host_installed():
    """A host environment with nothing in it, for a step that reads the host's values; put back after."""
    from mas.runtime import hostenv

    if hostenv.installed():
        yield
        return
    hostenv.install({})
    try:
        yield
    finally:
        hostenv._HOST, hostenv._INSTALLED = {}, False  # noqa: SLF001


@contextlib.contextmanager
def _world(sandbox: "_Sandbox"):
    """A run the environment steps act on: a control, a fixture on a loopback port, a virtual clock."""
    from mas.lab.benchmark.environment.control import EnvironmentControlAdapter
    from mas.lab.benchmark.environment.engine import RunEnvironment
    from mas.lab.benchmark.environment.model import ClockSpec, EnvironmentSpec, Limits, RunCoordinates
    from mas.library.standard.lib.environment_port import reset_environment_port, set_environment_port

    with _server() as server:
        env = RunEnvironment(
            EnvironmentSpec(clock=ClockSpec(kind="virtual"), limits=Limits()),
            run=RunCoordinates(experiment="kit", scenario="s1"),
            work_dir=sandbox.cwd,
            control=EnvironmentControlAdapter(_FakeControl()),
            session_id="kit-session",
            fixtures=_FakeFixtures(server),  # type: ignore[arg-type]
        )
        env.fixture_keys = ("kit",)
        token = set_environment_port(env)
        try:
            yield env
        finally:
            reset_environment_port(token)
            env.close()


@contextlib.contextmanager
def _batch_runner(sandbox: "_Sandbox"):
    """The lab's batch registry with a runner that completes a batch at once, and ids that do not change."""
    from unittest import mock

    from mas.lab.benchmark import control

    def done(handle: Any) -> None:
        handle.status = "complete"

    control.set_batch_runner(done)
    try:
        with mock.patch.object(control.uuid, "uuid4", lambda: uuid.UUID(int=7)):
            yield
    finally:
        control.reset_batches()


@contextlib.contextmanager
def _finished_batch(sandbox: "_Sandbox"):
    from mas.lab.benchmark import control

    out = sandbox.out / "batch"
    out.mkdir(exist_ok=True)
    control._BATCHES["kit-batch"] = control.BatchHandle(
        "kit-batch", sandbox.out / "experiment.yaml", out, status="complete"
    )
    try:
        yield
    finally:
        control.reset_batches()


@contextlib.contextmanager
def _offline_judge(sandbox: "_Sandbox"):
    """The judge of the metrics is the offline one the lab ships for tests: it reaches no model."""
    from unittest import mock

    from mas.runtime import hostenv

    # the judge library reads its price list from the web when it is imported, unless it is told to use its own
    with (
        hostenv.overlay({"MAS_MCE_OFFLINE": "1"}),
        mock.patch.dict(os.environ, {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}),
    ):
        yield


def _with_services(sandbox: "_Sandbox") -> None:
    """An infra bundle with one service: a process that sleeps (it is the only thing the kit starts besides itself)."""
    command = json.dumps([sys.executable, "-c", "import time; time.sleep(30)"])
    _write(
        sandbox,
        "infra/services.yaml",
        "apiVersion: infra/v1\nkind: ServiceBundle\nmetadata: {name: kit}\nspec:\n  services:\n"
        f"    kit-svc:\n      backend: process\n      command: {command}\n",
    )


def _service(started: bool):
    """The service manager of the lab with the bundle of the sandbox; whatever it started is stopped at the end."""

    @contextlib.contextmanager
    def around(sandbox: "_Sandbox"):
        import signal

        from mas.ctl.service import engine
        from mas.lab.benchmark import service_manager as sm

        before = (dict(sm._MANAGERS), set(sm._KEEP_RUNNING))  # noqa: SLF001
        # The first service a process starts arms the engine's exit cleanup (an atexit hook and a TERM and HUP handler,
        # once per process). That is the engine's bookkeeping, undone here with the managers it belongs to.
        armed = engine._cleanup_armed, dict(engine._previous_handlers)  # noqa: SLF001
        handlers = {n: signal.getsignal(n) for n in engine._EXIT_SIGNALS}  # noqa: SLF001
        try:
            if started:
                sm.shared_manager(sandbox.out / "infra" / "services.yaml", output_dir=sandbox.out).start("kit-svc")
            yield
        finally:
            sm.stop_all_shared(include_keep_running=True)
            sm._MANAGERS.clear()  # noqa: SLF001
            sm._MANAGERS.update(before[0])  # noqa: SLF001
            sm._KEEP_RUNNING.clear()  # noqa: SLF001
            sm._KEEP_RUNNING.update(before[1])  # noqa: SLF001
            engine._cleanup_armed = armed[0]  # noqa: SLF001
            engine._previous_handlers.clear()  # noqa: SLF001
            engine._previous_handlers.update(armed[1])  # noqa: SLF001
            for number, handler in handlers.items():
                signal.signal(number, handler)

    return around


class _FakeNeo4j:
    """The Neo4j driver as far as ``neo4j_dump`` uses it: one session that holds a node and an edge."""

    class _Node(dict):
        labels = frozenset({"Session", "KGNode"})

    def __init__(self, *_a: Any, **_k: Any) -> None:
        pass

    def session(self, **_k: Any) -> Any:
        node = self._Node(id="kit-session", sessionId="kit-session", appName="kit")

        class Session:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_exc: Any) -> None:
                return None

            def run(self, query: str, **_kw: Any) -> list[dict]:
                return [{"n": node}] if "RETURN n" in query else []

        return Session()

    def close(self) -> None:
        return None


@contextlib.contextmanager
def _neo4j(sandbox: "_Sandbox"):
    from unittest import mock

    with mock.patch("neo4j.GraphDatabase.driver", _FakeNeo4j):
        yield


def __getattr__(name: str) -> Any:
    """``KitPlot``: a figure the ``ggplot`` step can be given by its class path (it needs the plotting libraries)."""
    if name != "KitPlot":
        raise AttributeError(name)
    from mas.lab.plots.mas_plot import MASPlot

    class KitPlot(MASPlot):
        plot_type = "kit_plot"

        def build(self, data: Any = None) -> Any:
            import pandas as pd
            from plotnine import aes, geom_col, ggplot

            frame = pd.DataFrame({"x": ["a", "b"], "y": [1.0, 2.0]})
            return ggplot(frame, aes("x", "y")) + geom_col() + self.theme()

    KitPlot.__module__ = __name__
    globals()["KitPlot"] = KitPlot
    return KitPlot


def _spec(**kw: Any) -> dict[str, Any]:
    return kw


_RUN = "{out}"
_EVENTS = "{out}/traces/events.jsonl"
_SPANS = "{out}/otel_sdk_spans.jsonl"
_KG = "{out}/kg.jsonld"
_STORE = {"type": "filesystem", "path": "{out}/store"}
_NEO4J = {"uri": "bolt://127.0.0.1:7687", "dry_run": True}

REGISTERED_EXECUTE: dict[str, dict[str, Any]] = {
    "analysis": _spec(upstream={"exp": {"type": "experiment", "metadata": {"dataset": "kit"}}}),
    "await_batch": _spec(config={"batch_id": "kit-batch"}, setup=_experiment_files, around=_finished_batch),
    "checkpoint": _spec(config={"label": "kit"}, world=True),
    "clickhouse_dump": _spec(config={"session_id": "kit-session"}, around=_clickhouse(_span_rows())),
    "clock_advance": _spec(config={"by": 5}, world=True),
    "compare_kg": _spec(config={"candidate_kg_path": _KG, "reference_kg_path": _KG}, setup=_with_kg),
    "compare_otel_spans": _spec(config={"reference": _SPANS, "candidate": _SPANS}, setup=_with_spans),
    "dataset": _spec(config={"path": "{out}/dataset.yaml"}, files={"dataset.yaml": _DATASET}),
    "deserialize": _spec(config={"artifact_kind": "events", "store": _STORE}, setup=_with_store),
    "diff_trajectories": _spec(
        config={"baseline_dir": "{out}/base", "candidate_dir": "{out}/cand"}, setup=_with_trajectories
    ),
    "eval_mce": _spec(
        config={
            "events_path": _EVENTS,
            "metrics": ["goal_success_rate"],
            "scenario": "s1",
            "test": "item1",
            "overwrite": True,
        },
        setup=_with_events,
        around=_offline_judge,
        warm=("metrics_computation_engine.llm_judge.jury",),
        secrets={"openai": "kit-key"},
    ),
    "events_to_otel": _spec(config={"events_path": _EVENTS}, setup=_with_events),
    "export_otel": _spec(config={"spans_path": _SPANS, "dry_run": True}, setup=_with_spans),
    "fixture_restart": _spec(config={"fixture": "kit-fixture"}, world=True),
    "gather_level": _spec(
        config={"artifact_paths": ["{out}/a.csv", "{out}/b.csv"]}, files={"a.csv": _CSV_A, "b.csv": _CSV_A}
    ),
    "ggplot": _spec(config={"class": "mas.testkit.contracts.step:KitPlot", "formats": ["svg"]}),
    "hitl_answer": _spec(config={"text": "yes"}, world=True),
    "http_call": _spec(config={"fixture": "kit-fixture", "path": "/ping", "method": "GET"}, world=True),
    "inject": _spec(config={"text": "hello"}, world=True),
    "inject_experiment": _spec(
        config={"experiment": "{out}/experiment.yaml"},
        setup=_experiment_files,
        upstream={"propose": {"data": {"prompts": [{"id": "p1", "user_prompt": "hello"}]}}},
    ),
    "join_dataframe": _spec(
        config={"inputs": ["a.csv", "b.csv"], "operation": "merge", "on": ["scenario", "item_id", "run_idx"]},
        files={"a.csv": _CSV_A, "b.csv": _CSV_B},
    ),
    "kill_switch": _spec(config={"reason": "kit"}, world=True),
    "list_clickhouse_sessions": _spec(
        config={"dataset_id": "kit-dataset"}, around=_clickhouse([{"session_id": "s1"}, {"session_id": "s2"}])
    ),
    "metrics_to_dataframe": _spec(
        config={"run_dir": "{out}/run", "scenario": "s1", "test": "item1", "run": "r0"}, setup=_with_metrics
    ),
    "neo4j_dump": _spec(config={"session_id": "kit-session"}, around=_neo4j),
    "neo4j_push": _spec(config={"kg_path": _KG, **_NEO4J}, setup=_with_kg),
    "next_runs": _spec(
        imports_lab=True,
        config={"experiment": "{out}/experiment.yaml", "scores_path": "{out}/scores.json", "keep_n": 1},
        setup=_experiment_files,
        files={"scores.json": '{"s1": 0.9, "s2": 0.1}'},
    ),
    "normalize_events": _spec(config={"events_path": _EVENTS}, setup=_with_events),
    "normalize_otel": _spec(config={"spans_path": _SPANS}, setup=_with_spans),
    "pause": _spec(config={"reason": "kit"}, world=True),
    "plot": _spec(
        config={"spec": "shapley_bars"},
        upstream={"scores": {"data": {"shapley_values": [{"capability": "plan", "mean": 0.5, "std": 0.1}]}}},
    ),
    "plot_communication_flow": _spec(config={"log_path": _EVENTS}, setup=_with_events),
    "plot_message_graph": _spec(config={"kg_path": "{out}/kg.json"}, setup=_with_kg),
    "plot_multilevel_trajectory": _spec(config={"log_path": _EVENTS}, setup=_with_events),
    "plot_multilevel_trajectory_kg": _spec(config={"kg_path": _KG}, setup=_with_kg),
    "plot_trajectory": _spec(config={"log_path": _EVENTS}, setup=_with_events),
    "plotnine": _spec(
        config={"data": "a.csv", "mapping": {"x": "scenario", "y": "value"}, "geom": "col"},
        files={"a.csv": _CSV_A},
    ),
    "processor": _spec(config={"input": _EVENTS, "format": "mermaid"}, setup=_with_events),
    "resume": _spec(world=True),
    "schedule_experiment": _spec(
        imports_lab=True, config={"experiment": "{out}/experiment.yaml"}, setup=_experiment_files, around=_batch_runner
    ),
    "serialize": _spec(
        config={"artifact_kind": "events", "source_step": "up", "source_key": "events", "store": _STORE},
        upstream={"up": {"data": lambda sb: {"events": _kit_events()}}},
    ),
    "service_start": _spec(
        config={"service": "kit-svc", "health_timeout": 0}, setup=_with_services, around=_service(started=False)
    ),
    "service_stop": _spec(config={"service": "kit-svc"}, setup=_with_services, around=_service(started=True)),
    "shell": _spec(config={"command": "echo kit"}),
    "steer": _spec(config={"text": "go on"}, world=True),
    "validate_kg": _spec(config={"kg_path": _KG}, setup=_with_kg),
    "verify_events": _spec(config={"events_path": _EVENTS}, setup=_with_events),
    "verify_otel": _spec(config={"spans_path": _SPANS}, setup=_with_spans),
}


# The config a step needs before it can be built at all (a key it requires), by plugin name. The kit adds these keys
# to every config it builds the step from, so a step that refuses an empty config is still checked.
REGISTERED_CONFIG: dict[str, dict[str, Any]] = {"processor": {"processor": "trajectory_plotter"}}


def subject_for(cls: type, plugin_name: str, params: dict) -> StepSubject:
    """The subject of a registered step: it is built from a name and a config, ``params`` are not a constructor's."""
    base = REGISTERED_CONFIG.get(plugin_name, {})
    return StepSubject(lambda n, c, **k: cls(n, {**base, **c}, **k), plugin_name, dict(base))


def run_invariants(subject: StepSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("step", declared(subject)))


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
        subject = self._subject()
        why = Applies("step", declared(subject)).outside(inv_id)
        if why:
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
