#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Alias manifests for the runtime registry."""

from __future__ import annotations

from typing import Any

from mas.runtime.registry.manifests import ManifestKind, clean_mapping, load_resource_yaml, validate_manifest
from mas.runtime.workspace_config import RuntimeWorkspaceConfig

_ALIASES = ManifestKind("PluginAliasManifest", "aliases.schema.yaml", "alias", spec_key="aliases")
_RESOURCE = "aliases.yaml"


def validate_alias_manifest(raw: Any, *, name: str = "aliases") -> dict[str, str]:
    return validate_manifest(raw, _ALIASES, name=name)


def load_default_aliases() -> dict[str, str]:
    return validate_alias_manifest(load_resource_yaml(_RESOURCE), name="runtime-default-aliases")


def load_config_aliases(config: RuntimeWorkspaceConfig | None = None) -> dict[str, str]:
    ws = config or RuntimeWorkspaceConfig.load()
    return validate_alias_manifest(ws.aliases, name="workspace-aliases")


def load_deprecated_aliases() -> dict[str, str]:
    """Aliases that still resolve, with a one-time warning, until a later release removes them."""
    raw = load_resource_yaml(_RESOURCE)
    spec = raw.get("spec") if isinstance(raw.get("spec"), dict) else {}
    validate_alias_manifest(raw, name="runtime-default-aliases")
    return clean_mapping(spec.get("deprecated_aliases"))


def load_aliases(config: RuntimeWorkspaceConfig | None = None) -> dict[str, str]:
    aliases = load_default_aliases()
    aliases.update(load_config_aliases(config))
    return aliases
