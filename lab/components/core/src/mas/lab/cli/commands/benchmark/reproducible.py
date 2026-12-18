#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Is a lab reproducible? Nothing that changes its result is left to the machine.

The infra is given at run time and only *routes* (``gpt-4o`` goes to this endpoint, with that prefix, that key). It
does not decide which model answers, how long an answer may be, or what happens on the way (a failure injected, a
retry). Those belong to the lab: it names its model, and an infra file that sets a generation limit or adds a
pipeline step must be one the lab carries (a scenario ``infra_refs`` file inside the lab folder).

Two things make a lab depend on its machine:

* it names no model, so the user's infra defaults choose it;
* the infra of the machine sets generation limits, a runtime engine, or a pipeline step that changes behaviour
  (fault injection, retry, ...) which the lab does not declare. A cache or a scheduler changes no result and is
  allowed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.runtime.spec.yaml_errors import YamlLoadError, safe_yaml_load

_UNNAMED = {"", "any", "default", "none", "null"}


def _names_a_model(block: Any) -> bool:
    """True when ``block`` (an ``experiment`` or a scenario mapping) names a concrete model."""
    if not isinstance(block, dict):
        return False
    if str(block.get("model") or "").strip().lower() not in _UNNAMED:
        return True
    models = block.get("models")
    if isinstance(models, dict):
        return any(str(v or "").strip().lower() not in _UNNAMED for v in models.values())
    return False


def non_reproducible_reasons(experiment_yaml: Path, *, infra_name: str | None = None) -> list[str]:
    """Why a run of this experiment depends on the machine; empty when the lab fixes everything that matters."""
    reasons = _unnamed_model_reasons(experiment_yaml)
    reasons += _undeclared_behaviour_reasons(experiment_yaml, infra_name)
    return reasons


def _unnamed_model_reasons(experiment_yaml: Path) -> list[str]:
    try:
        data: Any = safe_yaml_load(experiment_yaml.read_text(encoding="utf-8"), source=str(experiment_yaml)) or {}
    except (OSError, YamlLoadError):
        return []
    experiment = data.get("experiment", data) if isinstance(data, dict) else {}
    if not isinstance(experiment, dict):
        return []
    if _names_a_model(experiment):
        return []
    reasons: list[str] = []
    for scenario in experiment.get("scenarios") or []:
        if isinstance(scenario, dict) and not _names_a_model(scenario):
            reasons.append(
                f"scenario {scenario.get('id', '?')!r} names no model (`models: {{main: <model>}}`): "
                "the user's infra defaults would choose it"
            )
    return reasons


def _scenarios(experiment_yaml: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        data: Any = safe_yaml_load(experiment_yaml.read_text(encoding="utf-8"), source=str(experiment_yaml)) or {}
    except (OSError, YamlLoadError):
        return [], {}
    experiment = data.get("experiment", data) if isinstance(data, dict) else {}
    experiment = experiment if isinstance(experiment, dict) else {}
    return [s for s in experiment.get("scenarios") or [] if isinstance(s, dict)], experiment


def _undeclared_behaviour_reasons(experiment_yaml: Path, infra_name: str | None) -> list[str]:
    """What the infra of the machine adds to a scenario beyond the infra files the lab carries."""
    from mas.ctl.compose.behaviour import infra_behaviour, undeclared
    from mas.ctl.compose.runner import resolve_workspace_infra
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.workspace.config import WorkspaceConfig

    folder = experiment_yaml.resolve().parent
    scenarios, experiment = _scenarios(experiment_yaml)
    reasons: list[str] = []
    try:
        workspace = WorkspaceConfig.load(folder)
        for scenario in scenarios or [{}]:
            refs = [str(r) for r in (scenario.get("infra_refs") or experiment.get("infra_refs") or [])]
            run_refs = refs + ([infra_name] if infra_name else [])
            own = [r for r in refs if _inside(folder, r)]
            full = resolve_workspace_infra(workspace, anchor=folder, cli_refs=run_refs)
            declared = resolve_infra_refs(own, anchor=folder, workspace=workspace, catalog=True) if own else None
            for what in undeclared(infra_behaviour(full), infra_behaviour(declared) if declared else {}):
                sid = scenario.get("id", "?")
                reasons.append(f"scenario {sid!r}: the machine's infra adds {what}, the lab does not declare it")
    except Exception:  # an infra that does not resolve is reported by the run itself, with its own error
        return []
    return list(dict.fromkeys(reasons))


def _inside(folder: Path, ref: str) -> bool:
    if ":" in ref and "/" not in ref:
        return False
    return folder in (folder / ref).resolve().parents
