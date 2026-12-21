#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What every contract of the kit shares: invariants registered under ids that never change, run one by one.

An id is never reused and never renumbered, so a certificate that names it keeps its meaning.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

Invariants = dict[str, tuple[str, Callable[[Any], None]]]
Report = list[tuple[str, str, str, str]]


class NotChecked(Exception):
    """An invariant the kit could not run on this subject (no hook, no way to build the scenario): reported as skipped,
    never as held. It fails ``certify-all``: the kit is to build what it lacks."""


class NotApplicable(NotChecked):
    """An invariant about a feature the plugin does not declare (no timer, no ceiling, no identity). It is not part of
    this plugin's contract, so ``run_all`` leaves it out: the certificate holds no row for it. A kit that merely cannot
    build the scenario raises :class:`NotChecked` instead, which is a check that did not run."""


class Applies:
    """What a plugin declares, against what each invariant of its kit needs (``catalog/applies.d/<kit>.yaml``).

    An invariant that needs a feature the plugin does not declare is not part of its contract: ``run_all`` leaves it out
    and records why. ``declared`` is read from the plugin class (a flag it sets, the settings it takes), never from how
    it behaves."""

    def __init__(self, checks: str, declared: set[str] | frozenset[str]) -> None:
        from mas.testkit import catalog

        self.features, self.requires = catalog.applicability(checks)
        unknown = set(declared) - set(self.features)
        assert not unknown, f"{checks}: the kit detects {sorted(unknown)}, which its applies.d table does not describe"
        self.declared = frozenset(declared)

    def outside(self, inv_id: str) -> str | None:
        """Why ``inv_id`` is not in this plugin's contract, or ``None`` when it is."""
        need = self.requires.get(inv_id)
        if need is None or need in self.declared:
            return None
        return f"the plugin does not declare {self.features[need]}"


def make_registry() -> tuple[Invariants, Callable[[str, str], Callable]]:
    """A contract's invariants and the decorator that registers one under its id."""
    invariants: Invariants = {}

    def invariant(inv_id: str, statement: str):
        def register(fn: Callable[[Any], None]) -> Callable[[Any], None]:
            assert inv_id not in invariants, f"{inv_id} is used twice"
            invariants[inv_id] = (statement, fn)
            return fn

        return register

    return invariants, invariant


#: The failing trace of each invariant that failed or errored in the last :func:`run_all`, by id: the frames of the
#: check and the message that stopped it. A report shows it on request (``--trace``).
TRACES: dict[str, str] = {}
#: The invariants the last ``run_all`` left out because they are not in the plugin's contract, with the reason.
OUTSIDE_CONTRACT: dict[str, str] = {}


def _trace(exc: BaseException) -> str:
    frames = traceback.format_exception(type(exc), exc, exc.__traceback__)
    return "".join(frames).rstrip()


def run_all(
    invariants: Invariants, subject: Any, only: list[str] | None = None, applies: Applies | None = None
) -> Report:
    """Run each invariant on its own: ``(id, statement, verdict, detail)``, verdict ok, skip, fail or error.

    With ``applies``, an invariant the plugin's declarations leave out of its contract is not run and has no row."""
    TRACES.clear()
    OUTSIDE_CONTRACT.clear()
    report: Report = []
    for inv_id, (statement, fn) in invariants.items():
        if only and inv_id not in only:
            continue
        if applies and (why := applies.outside(inv_id)):
            OUTSIDE_CONTRACT[inv_id] = why
            continue
        try:
            fn(subject)
            report.append((inv_id, statement, "ok", ""))
        except NotApplicable as exc:
            OUTSIDE_CONTRACT[inv_id] = str(exc)  # not in this plugin's contract: no row, and not a skip
            continue
        except NotChecked as exc:
            report.append((inv_id, statement, "skip", str(exc)))
        except AssertionError as exc:
            TRACES[inv_id] = _trace(exc)
            report.append((inv_id, statement, "fail", str(exc)))
        except Exception as exc:  # noqa: BLE001  (a check that cannot run is reported, not hidden)
            TRACES[inv_id] = _trace(exc)
            report.append((inv_id, statement, "error", f"{type(exc).__name__}: {exc}"))
    return report


@dataclass(frozen=True)
class Kit:
    """A contract kit as its module declares it: its invariants, the kit name its ``applies.d`` table is filed under
    and the function that reads what a plugin declares. Everything else a kit needs (running it, one test per
    invariant) is derived from this."""

    invariants: Invariants
    checks: str | None = None
    declared: Callable[[Any], set[str] | frozenset[str]] | None = None

    def applies(self, subject: Any) -> Applies | None:
        if self.checks is None:
            return None
        return Applies(self.checks, self.declared(subject) if self.declared else set())

    def run(self, subject: Any = None, only: list[str] | None = None) -> Report:
        """Run each invariant on its own: ``(id, statement, verdict, detail)``, verdict ok, skip, fail or error."""
        return run_all(self.invariants, subject, only, self.applies(subject))

    def check(self, subject: Any, inv_id: str) -> None:
        """One invariant as a test: skipped when outside the plugin's contract, a failure carries the kit's statement
        and the trace of the check."""
        import pytest

        rows = self.run(subject, [inv_id])
        if not rows:
            pytest.skip(OUTSIDE_CONTRACT.get(inv_id) or "not in this plugin's contract")
        _, statement, verdict, detail = rows[0]
        assert verdict == "ok", f"{inv_id}: {statement}\n{detail}\n{TRACES.get(inv_id, '')}".rstrip()


class Conformance:
    """Pytest mixin every kit's ``<Kind>Conformance`` extends: set ``kit`` and define ``_subject``, and each invariant
    of the kit runs as one test."""

    kit: ClassVar[Kit]

    def _subject(self) -> Any:
        raise NotImplementedError

    def pytest_generate_tests(self, metafunc: Any) -> None:
        if "inv_id" in metafunc.fixturenames:
            metafunc.parametrize("inv_id", list(self.kit.invariants))

    def test_invariant(self, inv_id: str) -> None:
        self.kit.check(self._subject(), inv_id)


class PluginConformance(Conformance):
    """The mixin of a kit whose subject is a plugin built by ``make_plugin``: set ``plugin_class`` (or override
    ``make_plugin``) and the kit's ``subject_type`` is built over it."""

    subject_type: ClassVar[type]
    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self) -> Any:
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> Any:
        return self.subject_type(self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__)


def params_valid(schema: dict[str, Any], params: dict[str, Any]) -> bool:
    """Whether ``params`` fit a plugin's ``PARAMS_SCHEMA``."""
    import jsonschema

    return jsonschema.Draft7Validator(schema).is_valid(params)


def refuses_unknown_param(s: Any) -> None:
    """The schema refuses a parameter the plugin does not read (``s`` has ``schema()`` and ``examples()``): the body of
    the invariant every kit with a ``PARAMS_SCHEMA`` registers under its own id."""
    schema = s.schema()
    for params in s.examples():
        assert not params_valid(schema, {**params, "__nope__": 1}), "PARAMS_SCHEMA accepts a parameter nothing reads"


def params_examples(schema: dict[str, Any], params: dict[str, Any] | None = None, sample: Any = None) -> list[dict]:
    """The parameter sets a kit builds a plugin with: the ones it was given, else the ``examples`` of its
    ``PARAMS_SCHEMA`` (or the kit's ``sample`` of it), else the empty set when the schema accepts it."""
    import jsonschema

    if params is not None:
        return [params]
    if listed := schema.get("examples") or sample:
        return [dict(e) for e in listed]
    if not jsonschema.Draft7Validator(schema).is_valid({}):
        raise AssertionError("its PARAMS_SCHEMA requires parameters and lists no example of them: add `examples` to it")
    return [{}]


def chat_turn(n: int, *, tools: int = 0, text: str = "x") -> list[dict]:
    """One user turn: the question, then an assistant answer, with ``tools`` calls asked and answered in between."""
    out: list[dict] = [{"role": "user", "content": f"question {n} {text}"}]
    if tools:
        ids = [f"call-{n}-{i}" for i in range(tools)]
        out.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": i, "type": "function", "function": {"name": "t", "arguments": "{}"}} for i in ids
                ],
            }
        )
        out += [{"role": "tool", "tool_call_id": i, "content": f"result {i} {text}"} for i in ids]
    out.append({"role": "assistant", "content": f"answer {n} {text}"})
    return out


def unwrap_factory(make: Callable[..., Any]) -> Callable[..., Any] | None:
    """The class and params a ``lambda: cls(**params)`` closes over, so arguments can be added to the call."""
    cells = [c.cell_contents for c in (getattr(make, "__closure__", None) or ())]
    cls = next((c for c in cells if isinstance(c, type)), None)
    params = next((c for c in cells if isinstance(c, dict)), {})
    return (lambda **kw: cls(**{**params, **kw})) if cls is not None else None


def pid_alive(pid: int) -> bool:
    """Whether a process with this id exists (one this user may not signal still counts)."""
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_EVENT_KEYS = frozenset({"event", "kind", "plugin", "api", "reason", "agent_id", "session_id", "record"})


def probe_undeclared(
    kind: str,
    plugin: str,
    declared: Any,
    doors: Any,
    *,
    args: Any = None,
    probe: Callable[[], Any] | None = None,
    error: Callable[..., Exception] | None = None,
) -> list[str]:
    """Every API of ``kind`` the plugin did not declare is refused, and what is behind it does not move.

    ``doors`` maps a full API name to the host's function (the real one, over the real machine); ``args`` maps a name
    to the ``(args, kwargs)`` of a call; ``probe`` returns a snapshot of the state behind the APIs. The API is built as
    the host builds it, once, and each undeclared API is called in turn: it must raise ``ApiNotDeclared`` naming the
    API and carrying no value, leave exactly one ``api_refused`` event (and one count on the API), and leave the
    snapshot as it was. A declared API must reach its door. The same is asked again with the per-call checks on
    (``engine.api_debug``). Returns the problems found, one line each; empty when the gate holds."""
    import asyncio

    from mas.runtime.contracts.apis import ALL, ApiNotDeclared, build_api

    bad: list[str] = []
    for debug_on in (False, True):
        events: list[dict[str, Any]] = []
        api = build_api(
            kind,
            plugin,
            declared,
            doors,
            emit=events.append,
            probe=probe,
            debug_on=debug_on,
            error=error,
            context={"agent_id": "kit", "session_id": "kit"},
        )
        mode = "debug" if debug_on else "normal"
        for full, spec in ALL.items():
            if kind not in spec.kinds:
                continue
            fn = getattr(getattr(api, spec.group), spec.name)
            a, kw = (args or {}).get(full, ((), {}))
            before = probe() if probe else None
            if full in api.declared:
                if full not in doors:
                    continue
                try:
                    got = fn(*a, **kw)
                    if asyncio.iscoroutine(got):
                        got.close()
                except ApiNotDeclared as exc:
                    bad.append(f"{mode}: {full} is declared and was refused ({exc.why})")
                except Exception:  # noqa: BLE001  (the door itself may fail on the kit's arguments: it was reached)
                    pass
                continue
            n = len(events)
            try:
                got = fn(*a, **kw)
                if asyncio.iscoroutine(got):
                    got.close()
            except ApiNotDeclared as exc:
                if exc.api != full or exc.kind != kind:
                    bad.append(f"{mode}: {full} was refused as {exc.kind}/{exc.api}")
                if exc.why != "not_declared":
                    bad.append(f"{mode}: {full} was refused for {exc.why!r}, not as not_declared")
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{mode}: {full} raised {type(exc).__name__}, not ApiNotDeclared")
            else:
                bad.append(f"{mode}: {full} is not declared and was not refused")
                continue
            new = events[n:]
            if len(new) != 1 or new[0].get("event") != "api_refused" or new[0].get("api") != full:
                bad.append(f"{mode}: {full} left {len(new)} events, not one api_refused")
            if new and not set(new[0]) <= _EVENT_KEYS:
                bad.append(f"{mode}: the event of {full} carries {sorted(set(new[0]) - _EVENT_KEYS)}: names only")
            if probe and probe() != before:
                bad.append(f"{mode}: the refusal of {full} moved the state behind it")
        refused = sum(1 for v in ALL.values() if kind in v.kinds and v.full not in api.declared)
        if api.refused != refused:
            bad.append(f"{mode}: {api.refused} refusals counted, {refused} made")
    return bad
