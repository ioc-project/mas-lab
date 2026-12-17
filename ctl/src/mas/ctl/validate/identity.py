#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Identity check of ``mas-ctl validate`` the schemas cannot state.

The schemas hold the declared names (``metadata.name``, ``otel.app_name``, ``otel.mas_id``: not empty, not a
filesystem path). Here, for an ``events_to_otel`` step (no schema describes its config): a path as
``app_name``, and ``service_name`` without ``app_name``.
"""

from __future__ import annotations

from typing import Any, Iterator


def _iter_events_to_otel_configs(data: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for root_path, root in (
        ("spec.steps", (data.get("spec") or {}).get("steps") if isinstance(data.get("spec"), dict) else None),
        (
            "pipeline.steps",
            (data.get("pipeline") or {}).get("steps") if isinstance(data.get("pipeline"), dict) else None,
        ),
    ):
        if not isinstance(root, list):
            continue
        for idx, step in enumerate(root):
            if not isinstance(step, dict):
                continue
            if str(step.get("type") or "") != "events_to_otel":
                continue
            cfg = step.get("config")
            if isinstance(cfg, dict):
                yield f"{root_path}.{idx}.config", cfg


def collect_identity_issues(data: dict[str, Any]) -> list:
    """Return the ``events_to_otel`` identity errors of a document."""
    from mas.ctl.validate.validator import ValidationIssue

    issues: list = []
    for path, cfg in _iter_events_to_otel_configs(data):
        service_name = str(cfg.get("service_name") or "").strip()
        app_name = str(cfg.get("app_name") or "").strip()
        if "/" in app_name or "\\" in app_name:  # no schema describes this step's config
            issues.append(
                ValidationIssue(
                    "error",
                    f"{path}.app_name must be a declared identity, not a filesystem path: {app_name!r}",
                    path=f"{path}.app_name",
                )
            )
        if service_name and not app_name:
            issues.append(
                ValidationIssue(
                    "error",
                    "events_to_otel service_name is not MAS identity; set app_name or stamp app_name on the events",
                    path=f"{path}.service_name",
                )
            )

    return issues


__all__ = ["collect_identity_issues"]
