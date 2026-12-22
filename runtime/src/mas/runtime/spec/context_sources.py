#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure spec parser for ``spec.context_sources`` — same plugin-list shape as
``spec.observability`` (see ``mas.runtime.spec.obs``).

Currently the only consumer is library-skills, which reads the first plugin
id to pick the skill-plugin engine (native, adk, langchain), and an optional
per-plugin ``auto_inject: true`` to force ``run_skill_script`` even when no
listed skill has a ``scripts/`` directory. Skills with scripts inject that
tool automatically; ``activate_skill`` is implicit when ``spec.skills``
lists at least one skill — see
``mas.library.skills.plugins.system_tools``. The shape is kept generic so other ContextContract
source plugins can register here in the future without a schema change.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.spec.obs import SpecBindingError, normalize_obs_plugin


def parse_context_sources(raw: Any) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Parse ``spec.context_sources`` into (plugin_ids, plugin_configs).

    Accepted shapes, mirroring ``spec.observability``::

        context_sources:
          - native
        context_sources:
          - native:
              base_dir: ./skills/
    """
    if raw is None:
        return [], {}
    if not isinstance(raw, list):
        raise SpecBindingError(f"spec.context_sources must be a list, got {type(raw).__name__}")

    plugins: list[str] = []
    configs: dict[str, dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, str):
            plugins.append(normalize_obs_plugin(item))
        elif isinstance(item, dict):
            for raw_name, cfg in item.items():
                name = normalize_obs_plugin(str(raw_name))
                plugins.append(name)
                if isinstance(cfg, dict):
                    configs[name] = dict(cfg)
        else:
            raise SpecBindingError(f"context_sources list entries must be str or dict, got {type(item).__name__}")
    return plugins, configs


__all__ = ["parse_context_sources", "SpecBindingError"]
