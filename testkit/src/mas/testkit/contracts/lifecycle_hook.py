#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The lifecycle hook conformance kit.

A lifecycle hook (``type: lifecycle_hook``) is a plugin ``mas-ctl`` calls when an exposure or a run opens or closes:
``on(event, ctx)``. It is built without arguments, states its parameters as a JSON Schema (``PARAMS_SCHEMA``) and the
events it supports (``events``), may say in ``check(run, params)`` that a MAS does not fit it, may have a second step
on an opening event (``commit`` and ``abort``, called by the runner after ``on``), and never reads the process
environment: a secret comes from ``ctx.reveal``, and what it logs goes through ``ctx.log``, which masks it.

The kit calls the hook with the ``examples`` its ``PARAMS_SCHEMA`` lists (``[{}]`` when it lists none and takes no
required parameter). A hook with required parameters and no example is reported as not checked.

Run it from the command line, ``mas-ctl verify --plugin lifecycle_hook log``, or in pytest::

    class TestMyHook(LifecycleHookConformance):
        plugin_class = MyHook
"""

from __future__ import annotations

import contextlib
import inspect
import io
import logging
import os
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from unittest import mock

import jsonschema
import pytest
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

EVENTS = ("agent.opened", "agent.closed", "agent.failed", "run.started", "run.ended", "run.failed")
CANARY = "kit-secret-5e1d90b7c3"


def load_target(target: str) -> tuple[type, str]:
    """A registered name (``log``), ``module:Class`` or ``file.py:Class``."""
    from mas.testkit.validate import load_class_of

    return load_class_of(target, "lifecycle_hook")


class _Reads(dict):
    """``os.environ`` as a hook sees it: the names it asks for are noted."""

    def __init__(self, data: dict[str, str]) -> None:
        super().__init__(data)
        self.asked: list[str] = []

    def __getitem__(self, key: str) -> str:
        self.asked.append(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.asked.append(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.asked.append(str(key))
        return super().__contains__(key)


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=1)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@dataclass
class LifecycleHookSubject:
    make: Callable[[], Any]
    name: str

    def schema(self) -> dict[str, Any]:
        return dict(self.make().PARAMS_SCHEMA)

    def examples(self) -> list[dict[str, Any]]:
        schema = self.schema()
        if examples := schema.get("examples"):
            return [dict(e) for e in examples]
        if not jsonschema.Draft7Validator(schema).is_valid({}):
            return []
        return [{}]

    def events(self) -> list[str]:
        return [event for event in EVENTS if event in set(getattr(self.make(), "events", ()))]

    def run_binding(self) -> Any:
        from mas.ctl.hooks import Binding, RunBinding

        agent = Binding(agent_id="kit-agent", name="kit", a2a_url="http://127.0.0.1:9/", card={"name": "kit-agent"})
        return RunBinding(name="kit", version="1", description="a kit run", entry_agent="kit-agent", agents=(agent,))

    def context(
        self, event: str, params: dict[str, Any], log: logging.Logger, revealed: list[str] | None = None
    ) -> Any:
        from mas.ctl.compose.models import ResolvedInfra
        from mas.ctl.hooks import HookContext

        run = self.run_binding()

        def reveal(_ref: Any) -> str:
            if revealed is not None:
                revealed.append(CANARY)
            return CANARY

        return HookContext(
            event=event,
            hook_id="kit",
            params=params,
            run=run,
            binding=run.agents[0] if event.startswith("agent.") else None,
            infra=ResolvedInfra(),
            reveal=reveal,
            host_env={},
            log=log,
        )


@contextlib.contextmanager
def _watched() -> Iterator[tuple[io.StringIO, _Records, _Reads, str]]:
    """Run in an empty folder, with the output, the log and the environment watched."""
    out, records, env = io.StringIO(), _Records(), _Reads(dict(os.environ))
    root = logging.getLogger()
    old_level, old_cwd = root.level, os.getcwd()
    with tempfile.TemporaryDirectory(prefix="mas-kit-hook-") as folder:
        root.addHandler(records)
        root.setLevel(1)
        os.chdir(folder)
        try:
            with mock.patch.object(os, "environ", env):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    yield out, records, env, folder
        finally:
            os.chdir(old_cwd)
            root.setLevel(old_level)
            root.removeHandler(records)


def _fire(
    s: LifecycleHookSubject, hook: Any, event: str, params: dict[str, Any], log: logging.Logger, **kw: Any
) -> None:
    hook.on(event, s.context(event, params, log, **kw))


@invariant(
    "LH-01",
    "It declares its kind, lifecycle_hook, and its parameters as a valid JSON Schema (draft 7) for an object; "
    "a schema that requires parameters lists an example of them, so the kit can run the hook.",
)
def _declares(s: LifecycleHookSubject) -> None:
    hook = s.make()
    assert getattr(hook, "kind", None) == "lifecycle_hook", f"its kind is {getattr(hook, 'kind', None)!r}"
    schema = s.schema()
    jsonschema.Draft7Validator.check_schema(schema)
    assert schema.get("type") == "object", f"PARAMS_SCHEMA describes {schema.get('type')!r}, not an object"
    assert s.examples(), "its PARAMS_SCHEMA requires parameters and lists no example of them: the kit cannot run it"
    for params in s.examples():
        assert jsonschema.Draft7Validator(schema).is_valid(params), f"its own example {params} is refused"


@invariant(
    "LH-02",
    "events is a non-empty subset of agent.opened, agent.closed, agent.failed, run.started, run.ended and run.failed.",
)
def _events(s: LifecycleHookSubject) -> None:
    events = getattr(s.make(), "events", None)
    assert events, "it declares no event"
    unknown = sorted(set(events) - set(EVENTS))
    assert not unknown, f"it declares the unknown event {unknown[0]!r}"


@invariant("LH-03", "check(run, params) returns a list of text and has no side effect: no file, no output.")
def _check(s: LifecycleHookSubject) -> None:
    for params in s.examples():
        hook = s.make()
        with _watched() as (out, _records, _env, folder):
            problems = hook.check(s.run_binding(), params)
            written = os.listdir(folder)
        assert isinstance(problems, list), f"check returned {type(problems).__name__}, not a list"
        assert all(isinstance(p, str) for p in problems), "check returned a problem that is not text"
        assert not written, f"check wrote {written[0]!r}"
        assert not out.getvalue(), "check printed"


@invariant("LH-04", "on tolerates the same event twice, and a close that has no open before it.")
def _idempotent(s: LifecycleHookSubject) -> None:
    log = logging.getLogger("mas.kit.hook")
    for params in s.examples():
        for event in s.events():
            hook = s.make()
            _fire(s, hook, event, params, log)
            try:
                _fire(s, hook, event, params, log)
            except Exception as exc:
                raise AssertionError(f"{params}: {event} twice raised {type(exc).__name__}") from exc
        for event in s.events():
            if event.endswith(("closed", "ended")):
                try:
                    _fire(s, s.make(), event, params, log)
                except Exception as exc:
                    raise AssertionError(f"{params}: {event} with no open raised {type(exc).__name__}") from exc


@invariant("LH-05", "A secret revealed through ctx.reveal never reaches the log it was handed, nor an error text.")
def _no_leak(s: LifecycleHookSubject) -> None:
    for params in s.examples():
        for event in s.events():
            records = _Records()
            log = logging.getLogger("mas.kit.hook.leak")
            log.addHandler(records)
            log.setLevel(1)
            log.propagate = False
            seen: list[str] = []
            try:
                try:
                    _fire(s, s.make(), event, params, log, revealed=[])
                except Exception as exc:  # the runner keeps the type only; the kit checks the text for the same reason
                    seen.append(str(exc))
            finally:
                log.removeHandler(records)
            seen.extend(records.lines)
            assert not any(CANARY in text for text in seen), f"{params}: {event} put a revealed secret in the log"


@invariant("LH-06", "It is built without arguments: a hook is registered as a class and made with none.")
def _no_arguments(s: LifecycleHookSubject) -> None:
    hook = s.make()
    required = [
        name
        for name, p in inspect.signature(type(hook)).parameters.items()
        if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
    ]
    assert not required, f"its constructor needs {required}"


@invariant("LH-07", "It never reads the process environment: a secret is revealed through ctx.reveal.")
def _no_environment(s: LifecycleHookSubject) -> None:
    log = logging.getLogger("mas.kit.hook")
    for params in s.examples():
        hook = s.make()
        with _watched() as (_out, _records, env, _folder):
            hook.check(s.run_binding(), params)
            for event in s.events():
                _fire(s, hook, event, params, log)
        # The interpreter reads its own ``PYTHON*`` names (an event loop reads ``PYTHONASYNCIODEBUG``): not the hook.
        asked = [name for name in env.asked if not name.startswith("PYTHON")]
        assert not asked, f"{params}: it read the environment variable {asked[0]!r}"


@invariant("LH-08", "If it declares blocking, it is true or false: it says whether the caller waits for it.")
def _blocking_flag(s: LifecycleHookSubject) -> None:
    declared = getattr(s.make(), "blocking", True)
    assert isinstance(declared, bool), f"blocking is {type(declared).__name__}, not a bool"


OPENINGS = ("agent.opened", "run.started")


@invariant(
    "LH-09",
    "commit and abort, when it has them, tolerate a call with no on before it and the same call twice, and keep a "
    "revealed secret out of the log and the error text.",
)
def _second_step(s: LifecycleHookSubject) -> None:
    for params in s.examples():
        for method in [m for m in ("commit", "abort") if callable(getattr(s.make(), m, None))]:
            for event in [e for e in s.events() if e in OPENINGS]:
                records = _Records()
                log = logging.getLogger("mas.kit.hook.second")
                log.addHandler(records)
                log.setLevel(1)
                log.propagate = False
                hook = s.make()
                try:
                    for _ in range(2):
                        try:
                            getattr(hook, method)(event, s.context(event, params, log, revealed=[]))
                        except Exception as exc:
                            leaked = " and put a secret in its error" if CANARY in str(exc) else ""
                            raise AssertionError(
                                f"{params}: {method} on {event} raised {type(exc).__name__}{leaked}"
                            ) from exc
                finally:
                    log.removeHandler(records)
                assert not any(CANARY in text for text in records.lines), f"{params}: {method} put a secret in the log"


def declared(s: LifecycleHookSubject) -> set[str]:
    """``examples`` when the kit has parameters to run the hook with: it lists some, or its schema accepts none."""
    try:
        return {"examples"} if s.examples() else set()
    except Exception:  # noqa: BLE001  (a hook the kit cannot build or describe is reported by LH-01 and LH-06)
        return set()


def run_invariants(subject: LifecycleHookSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("lifecycle_hook", declared(subject)))


class LifecycleHookConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> LifecycleHookSubject:
        return LifecycleHookSubject(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        if why := Applies("lifecycle_hook", declared(self._subject())).outside(inv_id):
            pytest.skip(why)
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
