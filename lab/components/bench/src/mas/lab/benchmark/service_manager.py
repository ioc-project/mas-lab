#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""ServiceManager: the ``ServiceBundle`` adapter of the service engine (:mod:`mas.ctl.service`).

Reads ``infra/services.yaml`` (or any infra bundle) and starts, stops and probes the services it declares.
The engine does the work: a ``process`` service is a command in its own process group, a ``docker-compose``
one (engine kind ``compose``) a compose project; any other ``backend`` names a service provider registered
under ``type: service``. What stays here is the bundle format, the ``{output_dir}`` placeholders, the plain
env values a service exports to the run, and the ``catalogue`` backend.

Auto-start is part of ``mas-lab benchmark run``: a service whose ``triggers.observability_backends`` names the
flavour's backend starts before the run loop and stops after (:meth:`ServiceManager.for_benchmark`).

Manual CLI usage::

    mas-lab services start  --experiment path/to/mas-experiment.yaml
    mas-lab services stop   --experiment path/to/mas-experiment.yaml
    mas-lab services status --experiment path/to/mas-experiment.yaml
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from mas.ctl.service.engine import ServiceEngine
from mas.ctl.service.env import compile_env, export_env, exported_env, plain_env, release_env
from mas.ctl.service.providers import COMPOSE_PROJECT_PREFIX, http_ready
from mas.ctl.service.spec import EarlyExit, Health, ServiceError, ServiceHandle, ServiceSpec
from mas.runtime.secrets import SecretRef, load_checked_document
from mas.runtime.spec.infra_paths import experiment_infra_bundle_path, resolve_infra_bundle

logger = logging.getLogger(__name__)

# The scope of a bundle's services in the engine's pidfile layout: ``<output>/.environment/fixtures/.services/``.
_SCOPE = ".services"
_BACKEND_KINDS = {"docker-compose": "compose"}  # the bundle's backend name -> the engine's provider kind
_MANAGERS: dict[str, "ServiceManager"] = {}
_MANAGERS_LOCK = threading.Lock()
_KEEP_RUNNING: set[tuple[str, str]] = set()


def shared_manager(
    services_yaml: Path,
    *,
    output_dir: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> "ServiceManager":
    """One ServiceManager per bundle path so start and stop share PIDs."""
    key = str(Path(services_yaml).resolve())
    with _MANAGERS_LOCK:
        mgr = _MANAGERS.get(key)
        if mgr is None:
            template = {"output_dir": str(output_dir)} if output_dir is not None else None
            mgr = ServiceManager(services_yaml, template_vars=template)
            _MANAGERS[key] = mgr
        if base_env is not None:
            mgr.base_env = base_env  # what a process service may inherit; the CLI supplies it
        if output_dir is not None:
            # The newest batch owns new pidfiles; a running service keeps the one it wrote.
            mgr._template_vars["output_dir"] = str(output_dir)
        return mgr


def resolve_services_yaml(experiment_dir: Path, infra_name: str = "services") -> Path:
    """``<experiment>/infra/<name>.yaml``, else the workspace root's (shared across labs).

    The experiment's path is returned when neither exists: a missing bundle is a no-op manager that warns.
    """
    found = resolve_infra_bundle(experiment_dir, infra_name, search_workspace=True)
    if found is not None:
        return found
    local = experiment_infra_bundle_path(experiment_dir, infra_name)
    if local is not None:
        return local
    name = infra_name if infra_name.endswith(".yaml") else f"{infra_name}.yaml"
    return experiment_dir / "infra" / name


def _bundle_key(services_yaml: Path | str) -> str:
    return str(Path(services_yaml).resolve())


def mark_keep_running(name: str, services_yaml: Path | str = "") -> None:
    """Keep *name* of this services bundle running past the end of its level."""
    _KEEP_RUNNING.add((_bundle_key(services_yaml) if services_yaml else "", name))


def is_keep_running(name: str, services_yaml: Path | str = "") -> bool:
    return (_bundle_key(services_yaml) if services_yaml else "", name) in _KEEP_RUNNING


def stop_all_shared(*, include_keep_running: bool = False) -> None:
    with _MANAGERS_LOCK:
        managers = list(_MANAGERS.values())
    for mgr in managers:
        for name in list(mgr._started):
            if not include_keep_running and is_keep_running(name, mgr._services_yaml):
                continue
            mgr.stop(name)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class HealthCheckSpec:
    url: str = ""
    timeout: int = 15


@dataclass
class TriggersSpec:
    observability_backends: list[str] = field(default_factory=list)


@dataclass
class ServiceDef:
    name: str
    description: str = ""
    backend: str = "docker-compose"
    compose_file: str = ""  # relative to services.yaml
    command: list[str] = field(default_factory=list)  # backend=process only
    auto_start: bool = True
    required: bool = False  # a failed start or a health timeout raises instead of a warning
    env: dict[str, str | SecretRef] = field(default_factory=dict)  # a SecretRef reaches this service's child only
    health_check: HealthCheckSpec = field(default_factory=HealthCheckSpec)
    triggers: TriggersSpec = field(default_factory=TriggersSpec)

    # runtime-resolved
    compose_file_abs: Path = field(default_factory=Path, init=False, repr=False)


# ---------------------------------------------------------------------------
# ServiceManager
# ---------------------------------------------------------------------------


class ServiceManager:
    """Manages a set of services declared in ``infra/services.yaml``.

    When a service has ``backend: catalogue`` (or omits ``compose_file`` and its
    name matches an entry in the built-in ``mas-lab-services`` catalogue), the
    manager delegates lifecycle calls to :class:`mas.lab.services.CatalogueRegistry`.
    ``mas-lab-services`` is an optional dependency; catalogue services are skipped
    gracefully when it is not installed.

    Args:
        services_yaml:  Path to the services YAML file.
        template_vars:  Dict used to resolve ``{key}`` placeholders in env values.
                        Typically ``{"output_dir": str(output_dir)}``.
    """

    def __init__(
        self,
        services_yaml: Path,
        template_vars: dict[str, str] | None = None,
    ) -> None:
        self._services_yaml = services_yaml
        self._template_vars = template_vars or {}
        self._services: dict[str, ServiceDef] = {}
        self._started: set[str] = set()
        self._auto_start_names: set[str] = set()  # what ``with manager:`` starts
        self._catalogue: "Any | None" = None  # lazy CatalogueRegistry
        self._handles: dict[str, ServiceHandle] = {}  # engine state of each service started or stopped here
        self._engines: dict[Path, ServiceEngine] = {}  # one engine per pidfile root, so its exit cleanup sees them all
        self.base_env: Mapping[str, str] | None = None  # None: the host's child_env(), as before
        self._ctx: Any = None

        if services_yaml.exists():
            self._load(services_yaml)
        else:
            logger.debug("services.yaml not found: %s — ServiceManager is a no-op", services_yaml)

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    def __enter__(self) -> "ServiceManager":
        self._ctx = self.autostart(self._auto_start_names)
        self._ctx.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        ctx, self._ctx = self._ctx, None
        ctx.__exit__(*exc)

    @contextmanager
    def autostart(self, names: Iterable[str]) -> Iterator["ServiceManager"]:
        """Start *names* and, on exit, stop those this call started (not one a keep-running mark keeps)."""
        names = list(names)
        fresh = [name for name in names if name not in self._started]
        for name in names:
            self.start(name)
        try:
            yield self
        finally:
            for name in fresh:
                if name in self._started and not is_keep_running(name, self._services_yaml):
                    self.stop(name)

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def for_benchmark(cls, flavour, experiment_dir: Path, output_dir: Path):
        """The shared manager of the experiment's services bundle, as a context manager that starts the
        services whose ``triggers.observability_backends`` names the flavour's backend and stops them after.

        When the flavour is None or the services YAML is absent it starts nothing.
        """
        mgr = shared_manager(experiment_dir / "infra" / "services.yaml", output_dir=output_dir)
        obs_backend = ""
        if flavour is not None:
            try:
                # FlavourManifest exposes observability directly, not via .spec
                obs_backend = flavour.observability.backend
            except AttributeError:
                obs_backend = ""
        names = []
        for svc in mgr._services.values():
            if flavour is not None and svc.auto_start and obs_backend in svc.triggers.observability_backends:
                names.append(svc.name)
                logger.info("Service %r queued for auto-start (flavour backend=%r)", svc.name, obs_backend)
        return mgr.autostart(names)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self, name: str) -> bool:
        """Start a named service.  Returns True on success; a failure is a warning unless the service is ``required``.

        When no service is declared locally but the name matches a built-in
        catalogue entry, delegates to :class:`CatalogueRegistry` automatically.
        """
        svc = self._services.get(name)
        if svc is None:
            # Catalogue fallback: try the built-in catalogue for unknown names.
            return self._start_catalogue_fallback(name)
        if svc.backend == "catalogue":
            return self._catalogue_start(svc)
        spec = self._spec(svc)
        try:
            self._engine().start(spec, self._handle(name), inherit=exported_env() if spec.kind == "process" else None)
        except ServiceError as exc:
            if svc.required:
                raise
            logger.warning("Service %r did not start: %s", name, exc)
            return False
        self._apply_env(svc)
        self._started.add(name)
        logger.info("Service %r started", name)
        return True

    def stop(self, name: str) -> bool:
        """Stop a named service.  Returns True on success."""
        svc = self._services.get(name)
        if svc is None:
            logger.warning("Unknown service: %r", name)
            return False
        if svc.backend == "catalogue":
            return self._catalogue_stop(svc)
        ok = True
        try:
            self._engine().stop(self._spec(svc), self._handle(name), always=True)
        except ServiceError as exc:
            logger.warning("Service %r did not stop cleanly: %s", name, exc)
            ok = False
        self._restore_env(svc)
        self._started.discard(name)
        return ok

    def wait_healthy(self, name: str, timeout_s: float) -> bool | None:
        """Wait for the service's health URL. ``None`` when it declares none; False on a timeout,
        which raises for a ``required`` service."""
        svc = self._services.get(name)
        if svc is None or not svc.health_check.url:
            return None
        try:
            healthy = self._engine().wait_healthy(self._spec(svc, health=True), self._handle(name), timeout_s=timeout_s)
        except EarlyExit:
            healthy = False
        if not healthy and svc.required:
            raise ServiceError(f"service {name!r} is not healthy at {svc.health_check.url} after {timeout_s:g}s")
        return healthy

    def start_all(self) -> list[str]:
        """Start all declared services.  Returns list of started names."""
        started = []
        for name in self._services:
            if self.start(name):
                started.append(name)
        return started

    def stop_all(self) -> None:
        """Stop all services that were started by this manager."""
        for name in list(self._started):
            svc = self._services.get(name)
            if svc is not None:
                self.stop(name)
            else:
                # Started via catalogue fallback — not in _services dict.
                cat = self._get_catalogue()
                if cat is not None:
                    cat.stop(name)
                self._started.discard(name)

    def status(self, name: str | None = None) -> dict[str, dict[str, Any]]:
        """Return status dict for one named service or all services.

        Keys: ``running`` (bool), ``healthy`` (bool | None), ``container``.
        Includes services started via catalogue fallback even if not in services.yaml.
        """
        # Merge declared services + implicitly started catalogue services
        known = dict.fromkeys(self._services.keys())
        for n in self._started:
            known.setdefault(n, None)

        targets = [name] if name else list(known.keys())
        result: dict[str, dict[str, Any]] = {}
        for n in targets:
            svc = self._services.get(n)
            if svc is None:
                # Catalogue fallback service — delegate entirely to catalogue
                cat = self._get_catalogue()
                if cat is not None and n in cat.available():
                    result[n] = cat.status(n)
                else:
                    result[n] = {"running": False, "healthy": None, "container": None, "error": "unknown"}
                continue
            running = self._is_running(svc)
            healthy: bool | None = None
            if running and (svc.health_check.url or svc.backend == "catalogue"):
                healthy = self._health_check(svc)
            result[n] = {
                "running": running,
                "healthy": healthy,
                "container": f"{COMPOSE_PROJECT_PREFIX}-{svc.name}",
            }
        return result

    @property
    def service_names(self) -> list[str]:
        return list(self._services.keys())

    # ------------------------------------------------------------------
    # Internal: the engine
    # ------------------------------------------------------------------

    def _engine(self) -> ServiceEngine:
        """The pidfiles of a service live under the newest batch's output directory."""
        out = Path(self._template_vars.get("output_dir") or self._services_yaml.parent)
        root = out / ".environment" / "fixtures"
        if root not in self._engines:
            self._engines[root] = ServiceEngine(root, base_env=self.base_env, stop_on_exit=True)
        return self._engines[root]

    def _handle(self, name: str) -> ServiceHandle:
        return self._handles.setdefault(name, ServiceHandle(name=name, scope=_SCOPE))

    def _spec(self, svc: ServiceDef, *, health: bool = False) -> ServiceSpec:
        """The engine's view of a service. A health probe is part of it only when asked for: a start does not wait."""
        return ServiceSpec(
            name=svc.name,
            kind=_BACKEND_KINDS.get(svc.backend, svc.backend),
            command=tuple(svc.command),
            compose_file=str(svc.compose_file_abs) if svc.compose_file else "",
            env=self._resolve_env(svc),
            health=Health(url=svc.health_check.url, timeout_s=svc.health_check.timeout) if health else None,
            required=svc.required,
        )

    def _is_running(self, svc: ServiceDef) -> bool:
        if svc.backend == "catalogue":
            cat = self._get_catalogue()
            return bool(cat and cat.status(svc.name).get("running", False))
        spec = self._spec(svc)
        return self._engine().running(spec, self._handle(svc.name))

    def _health_check(self, svc: ServiceDef) -> bool:
        """True if the HTTP health endpoint returns 2xx."""
        if svc.backend == "catalogue":
            cat = self._get_catalogue()
            return cat.status(svc.name).get("healthy", False) if cat else False
        return http_ready(self._spec(svc, health=True), self._handle(svc.name))

    # ------------------------------------------------------------------
    # Internal: load
    # ------------------------------------------------------------------

    def _load(self, path: Path) -> None:
        data = load_checked_document(path)  # SecretRefs stay mappings: compile_env hydrates the env
        spec = data.get("spec") if isinstance(data.get("spec"), dict) else {}
        services_raw = spec.get("services") or data.get("services") or {}
        base_dir = path.parent

        for name, spec in services_raw.items():
            spec = spec or {}
            hc_raw = spec.get("health_check", {}) or {}
            tr_raw = spec.get("triggers", {}) or {}
            env_raw = compile_env(spec.get("env"), where=f"services.{name}")

            backend = spec.get("backend", "docker-compose")
            compose_file = spec.get("compose_file", "")
            command_raw = spec.get("command", [])
            if isinstance(command_raw, str):
                import shlex

                command_raw = shlex.split(command_raw)

            # Auto-promote to catalogue backend: when no compose_file is given
            # and the service name exists in the built-in catalogue.
            if backend == "docker-compose" and not compose_file:
                cat = self._get_catalogue()
                if cat is not None and name in cat.available():
                    backend = "catalogue"
                    logger.debug("Service %r: no compose_file — promoting to backend=catalogue", name)

            svc = ServiceDef(
                name=name,
                description=spec.get("description", ""),
                backend=backend,
                compose_file=compose_file,
                command=command_raw,
                auto_start=spec.get("auto_start", True),
                required=bool(spec.get("required", False)),
                env=env_raw,
                health_check=HealthCheckSpec(
                    url=hc_raw.get("url", ""),
                    timeout=int(hc_raw.get("timeout", 15)),
                ),
                triggers=TriggersSpec(
                    observability_backends=tr_raw.get("observability_backends", []),
                ),
            )
            if svc.compose_file:
                svc.compose_file_abs = base_dir / svc.compose_file
            else:
                svc.compose_file_abs = Path()
            self._services[name] = svc

        logger.debug("ServiceManager loaded %d service(s) from %s", len(self._services), path)

    def _resolve_env(self, svc: ServiceDef) -> dict[str, str | SecretRef]:
        """Substitute {template_vars} in plain env values. SecretRefs stay refs."""
        resolved: dict[str, str | SecretRef] = {}
        for k, v in svc.env.items():
            if isinstance(v, SecretRef):
                resolved[k] = v
                continue
            try:
                resolved[k] = v.format(**self._template_vars)
            except KeyError as exc:
                raise ValueError(
                    f"service {svc.name!r}: env {k}={v!r} uses unknown placeholder {exc}; "
                    f"available: {sorted(self._template_vars)}"
                ) from exc
        return resolved

    def _apply_env(self, svc: ServiceDef) -> None:
        """Export the plain env values to this process (shared by concurrent benchmarks).

        A SecretRef value is never exported: only the service's own child receives it.
        """
        export_env((id(self), svc.name), plain_env(self._resolve_env(svc)), label=svc.name)

    def _restore_env(self, svc: ServiceDef) -> None:
        """Release this service's exports; the last holder restores the previous value."""
        release_env((id(self), svc.name))

    # ------------------------------------------------------------------
    # Internal: catalogue delegation
    # ------------------------------------------------------------------

    def _get_catalogue(self) -> "Any | None":
        """Lazily return a CatalogueRegistry, or None if mas-lab-services is absent."""
        if self._catalogue is not None:
            return self._catalogue
        try:
            from mas.lab.services import CatalogueRegistry  # optional dep

            self._catalogue = CatalogueRegistry()
        except ImportError:
            logger.debug("mas-lab-services not installed — catalogue backend unavailable")
            self._catalogue = False  # sentinel: don't retry
        return self._catalogue if self._catalogue is not False else None

    def _catalogue_start(self, svc: ServiceDef) -> bool:
        """Start a catalogue service via CatalogueRegistry."""
        cat = self._get_catalogue()
        if cat is None:
            logger.warning(
                "Cannot start catalogue service %r: mas-lab-services not installed. "
                "Run: uv pip install -e mas-lab-services",
                svc.name,
            )
            return False
        ok = cat.start(svc.name)
        if ok:
            # Apply any local env overrides declared on top of catalogue defaults.
            if svc.env:
                self._apply_env(svc)
            self._started.add(svc.name)
        return ok

    def _catalogue_stop(self, svc: ServiceDef) -> bool:
        """Stop a catalogue service via CatalogueRegistry."""
        cat = self._get_catalogue()
        if cat is None:
            return True  # nothing to stop
        ok = cat.stop(svc.name)
        if svc.env:
            self._restore_env(svc)
        self._started.discard(svc.name)
        return ok

    def _start_catalogue_fallback(self, name: str) -> bool:
        """Fallback: start a catalogue service that is not declared in services.yaml.

        Allows ``mas-lab services start neo4j`` without any local services.yaml
        entry, as long as ``neo4j`` exists in the built-in catalogue.
        """
        cat = self._get_catalogue()
        if cat is None or name not in cat.available():
            logger.warning(
                "Unknown service %r — not in local services.yaml and not in catalogue (available in catalogue: %s)",
                name,
                cat.available() if cat else [],
            )
            return False
        logger.info("Service %r not in services.yaml — using built-in catalogue", name)
        ok = cat.start(name)
        if ok:
            self._started.add(name)
        return ok
