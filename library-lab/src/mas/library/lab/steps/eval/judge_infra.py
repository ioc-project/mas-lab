#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The infra a model step (a judge, a prompt proposer) calls its model through, apart from the agents'.

A step names ``infra_refs`` in its config; without them it uses the workspace infra, as the agents do.
Either way its calls run under their own scheduler bucket (see ``install_openai_llm_service``), so a judge
never takes a slot from, nor changes the limits of, the agents it scores.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from mas.lab.benchmark.pipeline.models import ConfigParam

if TYPE_CHECKING:
    from mas.lab.benchmark.pipeline.executor import ExecutionContext

INFRA_REFS_PARAM = ConfigParam(
    "infra_refs",
    list,
    default=None,
    description="Infra files the model is called through, relative to the experiment. Default: the workspace "
    "infra the agents use. The step's calls run under their own scheduler bucket either way.",
)


def judge_infra(config: dict[str, Any], ctx: "ExecutionContext") -> dict[str, Any]:
    """Arguments for ``install_openai_llm_service``: the step's ``infra_refs`` and the folder they are relative to."""
    refs = [str(ref) for ref in (config.get("infra_refs") or []) if str(ref).strip()]
    if not refs:
        return {}
    config_path = ctx.pipeline.config_path
    anchor = Path(config_path).parent if config_path else None
    return {"infra_refs": refs, "anchor": anchor}
