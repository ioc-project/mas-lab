#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The one engine behind every service a run depends on: fixtures, pipeline services, observability backends.

The engine starts a :class:`~mas.ctl.service.spec.ServiceSpec` on a caller-held
:class:`~mas.ctl.service.spec.ServiceHandle` through the provider its ``kind`` names (the runtime plugin
registry, ``type: service``), and owns what no provider should repeat: the loopback port and its one retry,
the data directory and the pidfile, readiness polling, the clock push, reference counts, teardown of a start
that did not finish, and the ``starting`` / ``ready`` / ``failed`` / ``stopped`` events.

It never reads the process environment: the caller hands in ``base_env``.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request

from mas.ctl.service.env import build_env
from mas.ctl.service.procs import allocate_loopback_port, safe_scope
from mas.ctl.service.providers import register_builtin_providers
from mas.ctl.service.spec import SERVICE_TYPE, EarlyExit, ServiceError, ServiceHandle, ServiceProvider, ServiceSpec
from mas.runtime.secrets.transport import opener_for

logger = logging.getLogger(__name__)

_EXIT_SIGNALS = tuple(s for s in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)) if s is not None)
_cleanup_engines: weakref.WeakSet[ServiceEngine] = weakref.WeakSet()
_cleanup_lock = threading.RLock()
_cleanup_armed = False
_previous_handlers: dict[int, Any] = {}


def close_every_engine() -> None:
    """Stop what every engine that asked for it started. ``keep_running`` is for the end of a level, not of the
    process: when the process ends, those go too."""
    with _cleanup_lock:
        engines = list(_cleanup_engines)
    for engine in engines:
        try:
            engine.close_all(force=True)
        except Exception:
            logger.debug("closing an engine at exit failed", exc_info=True)


def _on_signal(signum: int, frame: Any) -> None:
    """A TERM or HUP ends the process; its services go first, then the signal does what it would have done."""
    close_every_engine()
    previous = _previous_handlers.get(signum, signal.SIG_DFL)
    if callable(previous):
        previous(signum, frame)
        return
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _arm_exit_cleanup(engine: ServiceEngine) -> None:
    """Once per process: stop the services of *engine* at a normal exit, an uncaught error, Ctrl-C, TERM or HUP.
    (KILL and a power cut cannot be caught; the next batch, or ``mas-ctl service reap``, reaps those.)"""
    global _cleanup_armed
    with _cleanup_lock:
        _cleanup_engines.add(engine)
        if _cleanup_armed:
            return
        _cleanup_armed = True
    atexit.register(close_every_engine)
    if threading.current_thread() is not threading.main_thread():
        return  # a handler can only be set from the main thread; atexit still covers a normal exit
    for signum in _EXIT_SIGNALS:
        try:
            _previous_handlers[signum] = signal.signal(signum, _on_signal)
        except (ValueError, OSError):
            _previous_handlers.pop(signum, None)


# emit(event, spec, handle, payload, outcome): event is starting, ready, failed or stopped.
EmitFn = Callable[[str, ServiceSpec, ServiceHandle, dict[str, Any], str], None]
BindFn = Callable[[ServiceHandle], None]
RenderFn = Callable[[str], str]


class ServiceEngine:
    """Start, stop and count services. Thread-safe: a slow start holds only its own handle's lock."""

    def __init__(
        self,
        root: Path,
        *,
        base_env: Mapping[str, str] | None = None,
        emit: EmitFn | None = None,
        providers: Mapping[str, ServiceProvider] | None = None,
        noun: str = "service",
        stop_on_exit: bool = False,
    ) -> None:
        self.root = Path(root)  # ``<root>/<scope>/<name>.json`` is a pidfile, ``<name>/`` the data directory
        self.base_env = base_env  # what a child may inherit; None: the host's ``child_env()``
        self.emit = emit
        self.noun = noun  # how errors name a service ("fixture" for a run's fixtures)
        self.stop_on_exit = stop_on_exit  # stop what it started when the process ends, however it ends
        self._providers: dict[str, ServiceProvider] = dict(providers or {})
        self._entries: dict[tuple[str, str], tuple[ServiceSpec, ServiceHandle]] = {}
        self._lock = threading.RLock()  # re-entrant: a TERM handler may close services while this thread holds it

    # ------------------------------------------------------------------ providers

    def provider(self, kind: str) -> ServiceProvider:
        with self._lock:
            found = self._providers.get(kind)
        if found is not None:
            return found
        from mas.runtime.registry import get_registry

        register_builtin_providers()
        info = get_registry().resolve_by_type(SERVICE_TYPE, kind)
        if info is None:
            known = ", ".join(
                sorted(e.shortcuts[0] for e in get_registry().entries_of_type(SERVICE_TYPE) if e.shortcuts)
            )
            raise ServiceError(f"unknown service kind {kind!r} (installed: {known})")
        instance = info.load_class()()
        with self._lock:
            return self._providers.setdefault(kind, instance)

    # ------------------------------------------------------------------ lifecycle

    def ensure(
        self,
        spec: ServiceSpec,
        handle: ServiceHandle,
        *,
        inherit: Mapping[str, str] | None = None,
        bind: BindFn | None = None,
        render: RenderFn | None = None,
    ) -> ServiceHandle:
        """Start the service (or join it) and count one more holder."""
        handle.name = handle.name or spec.name
        with handle.lock:
            if not handle.started:
                try:
                    self.start(spec, handle, inherit=inherit, bind=bind, render=render)
                except BaseException:
                    self.teardown(spec, handle)
                    raise
            handle.refs += 1
        with self._lock:
            self._entries[(handle.scope, handle.name)] = (spec, handle)
        return handle

    def release(self, spec: ServiceSpec, handle: ServiceHandle, *, force: bool = False) -> bool:
        """One holder less; the last one stops it, unless ``keep_running``. True when it was stopped."""
        with handle.lock:
            handle.refs = max(0, handle.refs - 1)
            if (handle.refs > 0 or spec.keep_running) and not force:
                return False
            self.stop(spec, handle)
            return True

    def start(
        self,
        spec: ServiceSpec,
        handle: ServiceHandle,
        *,
        inherit: Mapping[str, str] | None = None,
        bind: BindFn | None = None,
        render: RenderFn | None = None,
    ) -> None:
        """Start it, or return when it already runs. Raises :class:`ServiceError`; a failed start leaves nothing.

        ``bind`` runs once the port and data directory are known (a caller publishes them there), then
        ``render`` fills each part of the command. An allocated port that is taken between "free" and
        "bound" gets one retry on a new number when the process dies at once.
        """
        with handle.lock:
            provider = self.provider(spec.kind)
            if handle.started:
                if provider.status(spec, handle, lambda: build_env(spec, self.base_env, inherit)):
                    return
                self.teardown(spec, handle)
            handle.name = handle.name or spec.name
            self._emit("starting", spec, handle)
            try:
                self._bind_paths(spec, handle)
                handle.data_dir.mkdir(parents=True, exist_ok=True)  # type: ignore[union-attr]
                allocated = False
                for attempt in (1, 2):
                    if handle.port is None:
                        if spec.port == "auto":
                            handle.port, allocated = allocate_loopback_port(), True
                        elif isinstance(spec.port, int):
                            handle.port = spec.port
                    if bind is not None:
                        bind(handle)
                    handle.command = tuple(render(part) for part in spec.command) if render else spec.command
                    try:
                        provider.prepare(spec, handle)
                        provider.start(spec, handle, lambda: build_env(spec, self.base_env, inherit))
                        handle.launched = True
                        self.wait_healthy(spec, handle)
                        break
                    except EarlyExit:
                        if not (allocated and attempt == 1):
                            raise
                        logger.warning(
                            "%s %s exited at once on port %s; retrying on a new port", self.noun, spec.name, handle.port
                        )
                        self.teardown(spec, handle)
                        handle.port = None
                handle.started = True
                with self._lock:
                    self._entries[(handle.scope, handle.name)] = (spec, handle)
                if self.stop_on_exit:
                    _arm_exit_cleanup(self)
                self._emit("ready", spec, handle, {"port": handle.port or 0})
            except Exception as exc:
                self._emit("failed", spec, handle, {"status": 0}, "failed")
                self.teardown(spec, handle)
                raise ServiceError(f"{self.noun} {spec.name!r} failed to start: {exc}") from exc

    def running(self, spec: ServiceSpec, handle: ServiceHandle, *, inherit: Mapping[str, str] | None = None) -> bool:
        """Is it running now, according to its provider?"""
        return self.provider(spec.kind).status(spec, handle, lambda: build_env(spec, self.base_env, inherit))

    def wait_healthy(self, spec: ServiceSpec, handle: ServiceHandle, timeout_s: float | None = None) -> bool:
        """Poll the spec's health probe until it passes or ``timeout_s`` (default the probe's own) is up.

        Returns False on a timeout when ``timeout_s`` is given; without it a timeout raises, as part of a
        start. A spec without a probe, or without a port to probe, is ready as soon as it was launched.
        """
        health = spec.health
        if health is None or (not health.url and handle.port is None):
            return True
        provider = self.provider(spec.kind)
        deadline = time.monotonic() + (health.timeout_s if timeout_s is None else timeout_s)
        pause = 0.01
        while True:
            if provider.health(spec, handle):
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(pause, left))
            pause = min(pause * 1.25, 0.5)
        if timeout_s is not None:
            return False
        url = health.url or f"http://{handle.host}:{handle.port}{health.path}"
        raise TimeoutError(f"{self.noun} {spec.name!r} health check timed out at {url}")

    def stop(
        self,
        spec: ServiceSpec,
        handle: ServiceHandle,
        *,
        inherit: Mapping[str, str] | None = None,
        always: bool = False,
    ) -> bool:
        """Stop it; True when it had to be forced. A handle that is not started is left alone unless ``always``,
        which also stops what an earlier process started: a pidfile is honoured only while its pid still runs
        the recorded command, a compose project is taken down.
        """
        with handle.lock:
            if not handle.started and not always:
                return False
            self._bind_paths(spec, handle)
            was_started = handle.started
            forced = False
            try:
                forced = self.provider(spec.kind).stop(
                    spec, handle, lambda: build_env(spec, self.base_env, inherit), spec.stop_grace_s
                )
            finally:
                self._reset(handle)
                if was_started:
                    self._emit("stopped", spec, handle, {"forced": 1 if forced else 0})
            return forced

    def restart(
        self,
        spec: ServiceSpec,
        handle: ServiceHandle,
        *,
        inherit: Mapping[str, str] | None = None,
        bind: BindFn | None = None,
        render: RenderFn | None = None,
    ) -> ServiceHandle:
        """Stop and start again on the same address; holders keep their references."""
        with handle.lock:
            refs = handle.refs
            self.stop(spec, handle, inherit=inherit)
            try:
                self.start(spec, handle, inherit=inherit, bind=bind, render=render)
            except BaseException:
                self.teardown(spec, handle)
                raise
            handle.refs = max(refs, 1)
            return handle

    def teardown(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        """Undo a start that did not finish: no orphan process, no stale pidfile."""
        if handle.launched or handle.pid is not None:
            try:
                self.provider(spec.kind).stop(spec, handle, lambda: build_env(spec, self.base_env), 0.5)
            except Exception:
                logger.warning(
                    "%s %s: cleanup after a failed start did not complete", self.noun, spec.name, exc_info=True
                )
        if handle.pidfile is not None:
            handle.pidfile.unlink(missing_ok=True)
        self._reset(handle)
        handle.pgid = None

    def push_clock(self, spec: ServiceSpec, handle: ServiceHandle, now_s: float) -> None:
        """Tell a clock-bound service the time. A failed push is logged, never raised."""
        if not handle.started or not spec.clock_path or handle.port is None:
            return
        url = f"http://{handle.host}:{handle.port}{spec.clock_path}"
        try:
            request = Request(
                url,
                data=json.dumps({"now": now_s}).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            opener_for(url).open(request, timeout=2).close()
        except (URLError, OSError) as exc:
            logger.debug("clock push failed for %s: %s", spec.name, exc)

    # ------------------------------------------------------------------ scopes

    def close_scope(self, scope: str, *, force: bool = False) -> None:
        self._close([key for key in self._keys() if key[0] == scope], force)

    def close_all(self, *, force: bool = False) -> None:
        """Stop every service ensured here, whatever its holders; ``keep_running`` ones only with ``force``."""
        self._close(self._keys(), force)

    def _keys(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._entries)

    def _close(self, keys: list[tuple[str, str]], force: bool) -> None:
        for key in keys:
            with self._lock:
                entry = self._entries.get(key)
            if entry is None or (entry[0].keep_running and not force):
                continue
            try:
                self.stop(*entry)
            except Exception:
                logger.debug("closing %s failed", key[1], exc_info=True)

    # ------------------------------------------------------------------ internals

    def _bind_paths(self, spec: ServiceSpec, handle: ServiceHandle) -> None:
        """Where this service's data directory and pidfile live; a running one keeps where it wrote."""
        if handle.started or (handle.pid is not None and handle.pidfile is not None):
            return
        scope_dir = self.root / safe_scope(handle.scope)
        handle.data_dir = scope_dir / spec.name
        handle.pidfile = scope_dir / f"{spec.name}.json"

    @staticmethod
    def _reset(handle: ServiceHandle) -> None:
        handle.pid = None  # pgid stays for inspection; a stopped handle is never signalled
        handle.proc = None
        handle.started = False
        handle.launched = False

    def _emit(
        self,
        event: str,
        spec: ServiceSpec,
        handle: ServiceHandle,
        payload: dict[str, Any] | None = None,
        outcome: str = "ok",
    ) -> None:
        if self.emit is not None:
            self.emit(event, spec, handle, payload or {}, outcome)
