#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Is a lab self-contained? A run that reads the workspace or the user's config is not reproducible.

A lab is reproducible when every scenario names the infra it runs on (``infra_refs``) and each of those files is
inside the lab's own folder. Anything else (the workspace ``config.yaml``, a named infra bundle, a file elsewhere)
is read from a machine, not from the lab: the same lab gives another result on another machine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def non_reproducible_reasons(experiment_yaml: Path, *, infra_name: str | None = None) -> list[str]:
    """Why a run of this experiment depends on the machine; empty when the lab is self-contained."""
    path = experiment_yaml.resolve()
    reasons: list[str] = []
    if infra_name:
        reasons.append(f"--infra {infra_name!r} is read from the workspace, not from the lab")
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return reasons
    experiment = data.get("experiment", data) if isinstance(data, dict) else {}
    scenarios = experiment.get("scenarios") if isinstance(experiment, dict) else None
    for scenario in scenarios or []:
        if not isinstance(scenario, dict):
            continue
        sid = scenario.get("id", "?")
        refs = scenario.get("infra_refs")
        if not refs:
            reasons.append(f"scenario {sid!r} names no infra_refs: it uses the workspace and user config")
            continue
        for ref in refs:
            ref = str(ref)
            if ":" in ref and "/" not in ref:  # a built-in ref such as ``standard:openai``
                continue
            target = (path.parent / ref).resolve()
            if path.parent.resolve() not in target.parents:
                reasons.append(f"scenario {sid!r}: infra file {ref!r} is outside the lab folder")
    return reasons
