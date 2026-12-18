#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A run's fixtures on the service engine (:mod:`mas.ctl.service`).

The registry keeps what is the lab's: scopes and their reference-count keys, the ``fixture.<name>.*`` variables
other fixtures interpolate, the ``fixture.*`` events, and the ``step`` kind. A ``process`` fixture is a service of
engine kind ``process``; ``service`` and ``step`` are lab providers handed to the same engine, so every kind gets
the same port allocation, readiness polling, teardown and events.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from mas.ctl.service.engine import ServiceEngine
from mas.ctl.service.env import build_env
from mas.ctl.service.pidfiles import reap_leftovers
from mas.ctl.service.providers import http_ready
from mas.ctl.service.spec import EnvFn, Health, ServiceError, ServiceHandle, ServiceSpec
from mas.lab.benchmark.environment.model import FixtureSpec
from mas.lab.benchmark.environment.variables import Variables

logger = logging.getLogger(__name__)

EmitFn = Callable[..., Any]


def _service_spec(spec: FixtureSpec) -> ServiceSpec:
    """The engine's view of a fixture. A process fixture without a port gets one; the others only if declared."""
    health = spec.health
    return ServiceSpec(
        name=spec.name,
        kind=spec.kind,
        command=spec.command,
        env={**spec.env, "MAS_FIXTURE_NAME": spec.name},
        env_mode=spec.env_mode,
        passthrough=spec.passthrough,
        port="auto" if spec.port is None and spec.kind == "process" else spec.port,
        health=Health(path=health.path, timeout_s=health.timeout_s, expect_status=health.expect_status)
        if health
        else None,
        clock_path=spec.clock.path if spec.clock else "",
        stop_grace_s=spec.stop_grace_s,
        keep_running=spec.keep_running,
        params={"service": spec.service, "infra": spec.infra, "start": spec.start, "stop": spec.stop},
    )


def _fixture_env(spec: FixtureSpec, base_env: Mapping[str, str]) -> dict[str, str]:
    """A fixture's environment: the allowlisted part of *base_env* (the CLI's ``child_env(lab=True)``),
    the ``passthrough`` keys of it, then the declared ``env`` (a SecretRef revealed here only)."""
    return build_env(_service_spec(spec), base_env)


@dataclass
class FixtureHandle(ServiceHandle):
    spec: FixtureSpec = field(kw_only=True, default=None)  # type: ignore[assignment]


class _StepProvider:
    """``kind: step``: start and stop are pipeline steps run on this registry."""

    def __init__(self, registry: "FixtureRegistry") -> None:
        self._registry = registry

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        if spec.params["start"] is None or spec.params["stop"] is None:
            raise ValueError(f"fixture {spec.name!r}: kind step requires start and stop")

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        _run_fixture_step(spec.params["start"], self._registry, scope_key=handle.scope)

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        return http_ready(spec, handle)

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        return handle.started

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        _run_fixture_step(spec.params["stop"], self._registry, scope_key=handle.scope)
        return False


class _BundleProvider:
    """``kind: service``: a service of an infra ``ServiceBundle``, run by the bundle's shared manager."""

    def __init__(self, registry: "FixtureRegistry") -> None:
        self._registry = registry

    def _manager(self, spec: ServiceSpec) -> Any:
        from mas.lab.benchmark.service_manager import resolve_services_yaml, shared_manager

        reg = self._registry
        yaml_path = resolve_services_yaml(reg.work_dir, spec.params["infra"] or "services")
        return shared_manager(yaml_path, output_dir=reg.output_dir, base_env=reg.base_env)

    def prepare(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        pass

    def start(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> None:
        if not self._manager(spec).start(spec.params["service"] or spec.name):
            raise ServiceError(f"service fixture {spec.name!r} failed to start")

    def health(self, spec: ServiceSpec, handle: ServiceHandle) -> bool:
        return http_ready(spec, handle)

    def status(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn) -> bool:
        return handle.started

    def stop(self, spec: ServiceSpec, handle: ServiceHandle, env: EnvFn, grace_s: float) -> bool:
        self._manager(spec).stop(spec.params["service"] or spec.name)
        return False


@dataclass
class FixtureRegistry:
    """One registry per benchmark batch."""

    output_dir: Path
    work_dir: Path
    emit: EmitFn | None = None
    # The environment fixtures may inherit. The CLI reads it and hands it in; this module never does.
    base_env: Mapping[str, str] = field(default_factory=dict)
    _emit_by_scope: dict[str, EmitFn] = field(default_factory=dict)
    vars: Variables = field(default_factory=Variables)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _vars_lock: threading.RLock = field(default_factory=threading.RLock)
    _handles: dict[tuple[str, str], FixtureHandle] = field(default_factory=dict)
    _service_engine: ServiceEngine | None = None

    @property
    def engine(self) -> ServiceEngine:
        """Pidfiles live at ``<output>/.environment/fixtures/<scope>/<name>.json``."""
        with self._lock:
            if self._service_engine is None:
                self._service_engine = ServiceEngine(
                    self.output_dir / ".environment" / "fixtures",
                    base_env=self.base_env,
                    emit=self._on_event,
                    providers={"step": _StepProvider(self), "service": _BundleProvider(self)},
                    noun="fixture",
                    stop_on_exit=True,
                )
            return self._service_engine

    def bind_emit(self, scope_key: str, emit: EmitFn) -> None:
        """Send the ``fixture.*`` events of this scope to one run's log.

        One registry serves a whole batch. A single ``emit`` slot would be overwritten by whichever
        run bound last, and parallel runs would write each other's fixture events.
        """
        with self._lock:
            self._emit_by_scope[scope_key] = emit

    def unbind_emit(self, scope_key: str, emit: EmitFn) -> None:
        with self._lock:
            if self._emit_by_scope.get(scope_key) is emit:
                del self._emit_by_scope[scope_key]

    def register(self, spec: FixtureSpec, *, scope_key: str = "") -> FixtureHandle:
        scope = scope_key or spec.scope
        with self._lock:
            handle = self._handles.get((spec.name, scope))
            if handle is None:
                handle = FixtureHandle(name=spec.name, scope=scope, spec=spec)
                self._handles[(spec.name, scope)] = handle
            return handle

    def url(self, name: str, *, scope_key: str = "") -> str:
        handle = self._require(name, scope_key=scope_key)
        port = handle.port
        if port is None:
            raise KeyError(f"fixture {name!r} has no port")
        return f"http://{handle.host}:{port}"

    def port(self, name: str, *, scope_key: str = "") -> int:
        handle = self._require(name, scope_key=scope_key)
        if handle.port is None:
            raise KeyError(f"fixture {name!r} has no port")
        return int(handle.port)

    def host(self, name: str, *, scope_key: str = "") -> str:
        return self._require(name, scope_key=scope_key).host

    def _require(self, name: str, *, scope_key: str = "") -> FixtureHandle:
        if scope_key:
            with self._lock:
                handle = self._handles.get((name, scope_key))
            if handle is not None and handle.started:
                return handle
            raise KeyError(f"unknown fixture {name!r}")
        with self._lock:
            named = [handle for (item, _), handle in self._handles.items() if item == name and handle.started]
        if len(named) == 1:
            return named[0]
        if not named:
            raise KeyError(f"unknown fixture {name!r}")
        raise KeyError(f"fixture {name!r} has {len(named)} instances; pass scope_key")

    def start(self, spec: FixtureSpec, *, scope_key: str = "") -> FixtureHandle:
        """Start (or join) a fixture. Slow starts hold only this fixture's lock."""
        handle = self.register(spec, scope_key=scope_key)
        self.engine.ensure(
            _service_spec(spec),
            handle,
            bind=self._publish_vars,
            render=lambda part: self._scope_vars(handle).interpolate(part),
        )
        return handle

    def start_once(self, spec: FixtureSpec, *, scope_key: str = "") -> FixtureHandle:
        return self.start(spec, scope_key=scope_key)

    def _publish_vars(self, handle: FixtureHandle) -> None:
        spec = handle.spec
        with self._vars_lock:
            self.vars[f"fixture.{spec.name}.host"] = handle.host
            self.vars[f"fixtures.{spec.name}.host"] = handle.host
            if handle.port is not None:
                url = f"http://{handle.host}:{handle.port}"
                for prefix in ("fixture", "fixtures"):
                    self.vars[f"{prefix}.{spec.name}.port"] = str(handle.port)
                    self.vars[f"{prefix}.{spec.name}.url"] = url
            self.vars[f"fixture.{spec.name}.data_dir"] = str(handle.data_dir)

    def _scope_vars(self, handle: FixtureHandle) -> Variables:
        """Interpolate against this scope key, not the last writer on the registry."""
        with self._vars_lock:
            local = Variables(dict(self.vars))
        scope = handle.scope
        with self._lock:
            entries = list(self._handles.items())
        for (name, key), other in entries:
            if key != scope or other.port is None:
                continue
            url = f"http://{other.host}:{other.port}"
            local[f"fixture.{name}.host"] = other.host
            local[f"fixture.{name}.port"] = str(other.port)
            local[f"fixture.{name}.url"] = url
            local[f"fixtures.{name}.host"] = other.host
            local[f"fixtures.{name}.port"] = str(other.port)
            local[f"fixtures.{name}.url"] = url
        if handle.port is not None:
            local["port"] = str(handle.port)
            local["host"] = handle.host
        if handle.data_dir is not None:
            local["data_dir"] = str(handle.data_dir)
        return local

    def _emit_for(self, handle: FixtureHandle | None) -> EmitFn | None:
        if handle is None:
            return None
        scope = handle.scope
        with self._lock:
            return self._emit_by_scope.get(scope)

    def push_clock(self, now_s: float, *, scope_keys: tuple[str, ...] | None = None) -> None:
        """Tell clock-bound fixtures the time; only this run's when ``scope_keys`` is given."""
        for (_name, scope_key), handle in list(self._handles.items()):
            if scope_keys is None or scope_key in scope_keys:
                self.engine.push_clock(_service_spec(handle.spec), handle, now_s)

    def release(self, name: str, *, force: bool = False, scope_key: str = "") -> None:
        handle = self._find(name, scope_key=scope_key)
        if handle is not None:
            self.engine.release(_service_spec(handle.spec), handle, force=force)

    def stop(self, name: str, *, scope_key: str = "") -> None:
        handle = self._find(name, scope_key=scope_key)
        if handle is not None:
            self.engine.stop(_service_spec(handle.spec), handle)

    def has(self, name: str, *, scope_key: str) -> bool:
        """True when this exact fixture/scope pair is registered (started or not)."""
        with self._lock:
            return (name, scope_key) in self._handles

    def _find(self, name: str, *, scope_key: str = "") -> FixtureHandle | None:
        """The handle for ``name``, started or not (a stopped fixture can be restarted).

        With a ``scope_key`` the answer is exactly that pair: another run's fixture of the
        same name is never returned. Without one the name must be unambiguous.
        """
        with self._lock:
            if scope_key:
                return self._handles.get((name, scope_key))
            named = [handle for (item, _), handle in self._handles.items() if item == name]
        started = [handle for handle in named if handle.started]
        if len(started) == 1:
            return started[0]
        if len(named) == 1:
            return named[0]
        return None

    def restart(self, name: str, *, scope_key: str = "") -> FixtureHandle:
        """Stop and start again on the same address; holders keep their references."""
        handle = self._find(name, scope_key=scope_key)
        if handle is None:
            raise KeyError(f"unknown fixture {name!r}")
        self.engine.restart(
            _service_spec(handle.spec),
            handle,
            bind=self._publish_vars,
            render=lambda part: self._scope_vars(handle).interpolate(part),
        )
        return handle

    def close_all(self, *, force: bool = False) -> None:
        self.engine.close_all(force=force)

    def _on_event(
        self, event: str, spec: ServiceSpec, handle: ServiceHandle, payload: dict[str, Any], outcome: str
    ) -> None:
        self._record(f"fixture.{event}", spec.name, handle=handle, outcome=outcome, payload=payload)  # type: ignore[arg-type]

    def _record(
        self,
        name: str,
        fixture: str,
        *,
        handle: FixtureHandle | None = None,
        outcome: str = "ok",
        payload: dict[str, Any] | None = None,
    ) -> None:
        emit = self._emit_for(handle) or self.emit
        if emit is None:
            return
        body = {"fixture": fixture}
        if payload:
            for key, value in payload.items():
                if isinstance(value, bool):
                    body[key] = int(value)
                elif isinstance(value, (int, float)):
                    body[key] = value
                elif value is None:
                    continue
                else:
                    body[key] = str(value)
        try:
            emit(
                name,
                source={"type": "fixture", "id": fixture, "fixture": fixture},
                payload=body,
                outcome=outcome,
            )
        except RuntimeError as exc:
            if "closed" not in str(exc):
                raise
            return


class _ScopeBound:
    """url/stop/restart on one scope key; never the unique-instance fallback."""

    def __init__(self, registry: FixtureRegistry, scope_key: str) -> None:
        self._registry = registry
        self._scope_key = scope_key

    def url(self, name: str) -> str:
        return self._registry.url(name, scope_key=self._scope_key)

    def port(self, name: str) -> int:
        return self._registry.port(name, scope_key=self._scope_key)

    def host(self, name: str) -> str:
        return self._registry.host(name, scope_key=self._scope_key)

    def restart(self, name: str) -> Any:
        return self._registry.restart(name, scope_key=self._scope_key)

    def stop(self, name: str) -> None:
        self._registry.release(name, force=False, scope_key=self._scope_key)


def _run_fixture_step(spec: Any, registry: FixtureRegistry, *, scope_key: str = "") -> None:
    """Run a kind-step fixture start/stop action on this registry."""
    import asyncio

    from mas.lab.benchmark.environment.clock import RunClock
    from mas.lab.benchmark.environment.events import EventLog
    from mas.lab.benchmark.environment.model import Limits, RunCoordinates
    from mas.lab.benchmark.environment.step import EnvironmentContext, instantiate_step

    step = instantiate_step(spec)
    ctx = EnvironmentContext(
        run=RunCoordinates(),
        clock=RunClock(),
        fixtures=_ScopeBound(registry, scope_key) if scope_key else registry,
        vars=registry.vars,
        events=EventLog(clock=RunClock(), run=RunCoordinates(), limits=Limits()),
        limits=Limits(),
        work_dir=registry.work_dir,
    )

    error: list[BaseException] = []
    handle: dict[str, Any] = {}

    def worker() -> None:
        async def main() -> None:
            handle["loop"] = asyncio.get_running_loop()
            handle["task"] = asyncio.current_task()
            await step.act(ctx)

        try:
            asyncio.run(main())
        except BaseException as exc:
            error.append(exc)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        worker()
        if error:
            raise error[0] from None
        return

    from mas.runtime.aio import new_thread

    thread = new_thread(worker, name="fixture-step")
    thread.start()
    thread.join(timeout=30.0)
    if thread.is_alive():
        # Cancel the step in its own loop, so the thread ends instead of running on unseen.
        loop, task = handle.get("loop"), handle.get("task")
        if loop is not None and task is not None:
            loop.call_soon_threadsafe(task.cancel)
            thread.join(timeout=2.0)
        raise TimeoutError(f"fixture step {getattr(spec, 'type', spec)!r} timed out")
    if error:
        raise error[0] from None


def reap_stale_fixtures(output_dir: Path) -> list[str]:
    """Kill the fixture and service groups an earlier run left, the old ``<output>/.services`` layout included."""
    out = Path(output_dir)
    return reap_leftovers(out / ".environment" / "fixtures", legacy_roots=(out / ".services",))
