#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Default-plugin manifests for the runtime registry.

Mirrors ``registry/aliases.py``: a package-shipped ``defaults.yaml`` (the built-in defaults) can be overridden
per-workspace via the ``defaults:`` block in ``config.yaml``. Values from ``config.yaml`` win over the package
defaults on a per-key basis.
"""

from __future__ import annotations

from typing import Any

from mas.runtime.registry.manifests import ManifestKind, load_resource_yaml, validate_manifest
from mas.runtime.workspace_config import RuntimeWorkspaceConfig

_DEFAULTS = ManifestKind("RuntimeDefaultsManifest", "defaults.schema.yaml", "defaults")
_RESOURCE = "defaults.yaml"


def validate_defaults_manifest(raw: Any, *, name: str = "defaults") -> dict[str, str]:
    """Validate ``raw`` against the ``RuntimeDefaultsManifest`` schema and flatten it.

    ``raw`` may either be a full manifest (``apiVersion``/``kind``/``metadata``/``spec``)
    or a bare mapping of default keys to values (as found under ``defaults:`` in
    ``config.yaml``), which is wrapped into a manifest before validation.
    """
    return validate_manifest(raw, _DEFAULTS, name=name)


def load_default_defaults() -> dict[str, str]:
    """Defaults shipped with mas-runtime (``defaults.yaml``)."""
    return validate_defaults_manifest(load_resource_yaml(_RESOURCE), name="runtime-default-defaults")


def load_config_defaults(config: RuntimeWorkspaceConfig | None = None) -> dict[str, str]:
    """Workspace overrides from ``config.yaml``'s ``defaults:`` block."""
    ws = config or RuntimeWorkspaceConfig.load()
    return validate_defaults_manifest(ws.defaults, name="workspace-defaults")


def load_defaults(config: RuntimeWorkspaceConfig | None = None) -> dict[str, str]:
    """Package defaults merged with (overridden by) workspace ``config.yaml`` overrides."""
    defaults = load_default_defaults()
    defaults.update(load_config_defaults(config))
    return defaults
