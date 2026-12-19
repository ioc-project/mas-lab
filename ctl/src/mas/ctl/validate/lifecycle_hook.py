#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-ctl validate`` for the ``hooks`` of an infra document.

It sees one document, so it checks what the rows say on their own: ids are unique, each plugin is an installed
``lifecycle_hook`` plugin, each ``events`` filter stays within what the plugin supports, each ``params`` fits the
plugin's ``PARAMS_SCHEMA``, a secret is a ``{secret: NAME}`` reference.
"""

from __future__ import annotations

from typing import Any


def collect_lifecycle_hook_issues(data: dict[str, Any], kind: str | None) -> list:
    from mas.ctl.validate.validator import ValidationIssue

    spec = data.get("spec") if isinstance(data.get("spec"), dict) else {}
    rows = spec.get("hooks")
    if str(kind or "").lower() != "infra" or not isinstance(rows, list):
        return []
    from mas.ctl.hooks.runner import hook_class, installed_hooks
    from mas.library.standard.lib.identity.rules import validate
    from mas.runtime.secrets import SecretRefError, prepare_manifest

    issues: list = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        path = f"spec.hooks.{index}"
        if not isinstance(row, dict):
            continue  # the schema reports it
        rid = str(row.get("id") or "")
        if rid in seen:
            issues.append(ValidationIssue("error", f"duplicate hook id {rid!r}", path=f"{path}.id"))
        seen.add(rid)
        cls = hook_class(str(row.get("plugin") or ""))
        if cls is None:
            known = ", ".join(installed_hooks()) or "none"
            issues.append(
                ValidationIssue(
                    "error", f"unknown hook plugin {row.get('plugin')!r} (installed: {known})", path=f"{path}.plugin"
                )
            )
        elif row.get("on_error") == "fail" and not _blocking(row, cls):
            issues.append(
                ValidationIssue(
                    "error",
                    f"hook {rid!r} is not blocking, so it cannot stop anything: on_error: fail needs a blocking hook",
                    path=f"{path}.on_error",
                )
            )
        if cls is not None and row.get("events"):
            unsupported = sorted(set(row["events"]) - set(getattr(cls, "events", ())))
            if unsupported:
                issues.append(
                    ValidationIssue(
                        "error",
                        f"hook plugin {row['plugin']!r} does not support {', '.join(unsupported)}",
                        path=f"{path}.events",
                    )
                )
        if row.get("where") and cls is not None:
            listened = set(row.get("events") or getattr(cls, "events", ()))
            about_agents = sorted(key for key in row["where"] if not key.startswith("run."))
            if about_agents and not any(event.startswith("agent.") for event in listened):
                issues.append(
                    ValidationIssue(
                        "error",
                        f"hook {rid!r} filters on {', '.join(about_agents)} but listens to no agent.* event, "
                        "so it would never apply",
                        path=f"{path}.where",
                    )
                )
        try:
            params = prepare_manifest(row.get("params") or {})
        except SecretRefError as exc:
            issues.append(ValidationIssue("error", str(exc), path=f"{path}.params"))
            continue
        if cls is not None:
            issues.extend(
                ValidationIssue("error", f"params {problem}", path=f"{path}.params")
                for problem in validate(params, cls.PARAMS_SCHEMA)
            )
    return issues


def _unmatched_agents(row: dict[str, Any], run: Any) -> list[str]:
    """Each ``agent_id`` pattern of the row's ``where`` that no agent of the MAS matches (zero matches is an error)."""
    from mas.ctl.hooks.runner import selects

    patterns = (row.get("where") or {}).get("agent_id")
    if not patterns or not run.agents:
        return []
    patterns = [patterns] if isinstance(patterns, str) else patterns
    return [
        f"where.agent_id: {pattern!r} matches no agent of this MAS"
        for pattern in patterns
        if not any(selects({"where": {"agent_id": [pattern]}}, run, binding) for binding in run.agents)
    ]


def _blocking(row: dict[str, Any], cls: type) -> bool:
    from mas.ctl.hooks.runner import is_blocking

    return is_blocking(row, cls)


def collect_hook_fit_issues(mas_config: dict[str, Any] | None, infra: Any) -> list:
    """What each active hook row says about this MAS (``LifecycleHook.check``), one issue per problem.

    ``infra`` is the resolved infra the Flavour bound (``active_hooks``). A row whose plugin is not installed is
    skipped: the infra-only pass reports it. A ``check`` that raises is reported by its error type only.
    """
    from mas.ctl.validate.validator import ValidationIssue

    rows = list(getattr(infra, "active_hooks", None) or [])
    if not rows or not mas_config:
        return []
    from mas.ctl.hooks.bindings import build_run_binding
    from mas.ctl.hooks.runner import hook_class

    run = build_run_binding(infra, mas_config=mas_config)
    issues: list = []
    for row in rows:
        cls = hook_class(str(row.get("plugin") or ""))
        if cls is None:
            continue
        path = f"spec.hooks.{row['id']}"
        problems = _unmatched_agents(row, run)
        try:
            problems += list(cls().check(run, row.get("params") or {}))
        except Exception as exc:  # the text of a hook's error may hold a secret: keep its type only
            problems.append(f"check failed ({type(exc).__name__})")
        issues.extend(ValidationIssue("error", f"hook {row['id']!r}: {problem}", path=path) for problem in problems)
    return issues
