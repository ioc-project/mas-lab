#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What a host (the CLI, the controller) handed this job, carried to run workers.

A spawned run worker is a fresh process: it never read the CLI's environment and inherits no module state. The
parent snapshots what its job holds (:func:`capture`: the job's run settings, the bound infra refs and the
LLM-cache default path) into the job payload and the worker installs it for the run (:func:`apply`). Nothing here
reads an environment variable.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Any


def capture() -> dict[str, Any]:
    """What this job holds, as plain data for a worker's job payload."""
    from mas.ctl.workspace.config import bound_infra_refs
    from mas.library.standard.lib.llm.cache import bound_default_path
    from mas.runtime import settings

    return {
        "settings": settings.snapshot(),
        "workspace_infra_refs": bound_infra_refs(),
        "llm_cache_path": bound_default_path(),
    }


@contextmanager
def apply(host: Mapping[str, Any] | None) -> Iterator[None]:
    """Install what :func:`capture` took for the duration of a run."""
    if not host:
        yield
        return
    from mas.ctl.workspace.config import bind_infra_refs
    from mas.library.standard.lib.llm.cache import bind_default_path
    from mas.runtime import settings

    with ExitStack() as stack:
        stack.enter_context(settings.using(host.get("settings") or {}))
        stack.enter_context(bind_infra_refs(host.get("workspace_infra_refs")))
        stack.enter_context(bind_default_path(host.get("llm_cache_path")))
        yield
