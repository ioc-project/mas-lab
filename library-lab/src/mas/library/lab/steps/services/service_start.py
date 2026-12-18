#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E402
from __future__ import annotations

"""service_start — pipeline step that provisions an infrastructure service.

Starts a named service from an ``infra/v1`` ``ServiceBundle`` (or a legacy
top-level ``services:`` map) in the experiment's ``infra/`` directory and
exports the service's env vars into the current process so subsequent steps
can consume them.

Typical use-case: start a fake OTel collector before per-run ``export_otel``
steps, then stop it with :class:`service_stop.ServiceStopStep` in the post
phase.

Config keys
-----------
service : str (required)
    Name of the service as declared in the infra bundle YAML.
infra : str, default "services"
    Infra bundle name.  Resolved as ``<experiment_dir>/infra/<name>.yaml``.
    Falls back to the workspace root's ``infra/<name>.yaml`` when not found
    locally.  Use ``"services"`` (default) for the backward-compatible
    ``infra/services.yaml``.
health_timeout : int, default 30
    Seconds to wait for the service's health URL to become reachable.  Zero
    disables the wait entirely (fire-and-forget).
keep_running : bool, default false
    Leave the service running after this level ends. The default is to stop
    it at the end of the level even when ``service_stop`` is omitted.

A start that fails, or a health wait that times out, is a warning and the pipeline goes on, unless the
service is declared ``required: true`` in its bundle: then the step raises.

Example (experiment-level ``pre:`` hook):

.. code-block:: yaml

    pre:
      - type: service_start
        name: start-otel
        config:
          service: otel-collector
          infra: local-test
          health_timeout: 30
"""

import logging
from pathlib import Path
from typing import Any, Optional

from mas.lab.benchmark.pipeline import PipelineStep, StepOutput
from mas.lab.benchmark.service_manager import resolve_services_yaml

logger = logging.getLogger(__name__)


def _resolve_infra_yaml(infra_name: str, ctx: Any, base_dir: Optional[Path] = None) -> Path:
    """``infra/<name>.yaml`` of the experiment (``base_dir`` overrides *ctx*'s directory), else the workspace's."""
    if base_dir is not None:
        exp_dir = base_dir
    else:
        config_path: Optional[Path] = getattr(getattr(ctx, "pipeline", None), "config_path", None)
        exp_dir = config_path.parent if config_path else Path(".")
    return resolve_services_yaml(exp_dir, infra_name)


class ServiceStartStep(PipelineStep):
    """Start a named service from an infra bundle and export its env vars.

    Intended to run in the ``pre`` phase (before the benchmark loop) so that
    infrastructure services are ready when per-run pipeline steps execute.

    Delegates lifecycle management to
    :class:`~mas.lab.benchmark.service_manager.ServiceManager`, which runs it on the service engine.
    """

    type = "service_start"

    def outputs_exist(self, output_dir: Path) -> bool:
        # Service lifecycle steps are always executed — they are idempotent
        # (ServiceManager skips start if already running) but must never be
        # skipped by the pipeline cache check.
        return False

    async def execute(self, ctx: Any) -> StepOutput:  # type: ignore[override]
        from mas.lab.benchmark.service_manager import mark_keep_running, shared_manager

        service_name: str = self.config["service"]
        infra_name: str = self.config.get("infra", "services")
        health_timeout: int = int(self.config.get("health_timeout", 30))

        services_yaml = _resolve_infra_yaml(infra_name, ctx)
        logger.info("service_start: starting %r from %s", service_name, services_yaml)

        output_dir = Path(getattr(ctx, "output_dir", ".") or ".")
        mgr = shared_manager(services_yaml, output_dir=output_dir)
        ok = mgr.start(service_name)
        if bool(self.config.get("keep_running")):
            mark_keep_running(service_name, services_yaml)

        if not ok:
            logger.warning(
                "service_start: failed to start service %r — continuing",
                service_name,
            )
            return StepOutput(metadata={"service": service_name, "started": False, "healthy": False})

        # Optional health-check wait: the engine's readiness poll on the service's health URL.
        healthy: Optional[bool] = None
        if health_timeout > 0:
            healthy = mgr.wait_healthy(service_name, health_timeout)
            if healthy is False:
                logger.warning("service_start: health check timed out for %r after %ds", service_name, health_timeout)

        return StepOutput(
            metadata={
                "service": service_name,
                "started": True,
                "healthy": healthy,
                "infra": infra_name,
                "services_yaml": str(services_yaml),
            }
        )
