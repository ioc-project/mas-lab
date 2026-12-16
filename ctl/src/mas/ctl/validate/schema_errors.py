#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Human-readable JSON Schema validation messages."""

from __future__ import annotations

import re
from typing import Any

from mas.ctl.validate.deprecations import hint_for_removed_experiment_key

_UNKNOWN_PROPERTY_RE = re.compile(
    r"^(?P<fields>(?:'[^']+'(?:,\s*)?)+)\s+do not match any of the regexes:\s+'\^x-'",
    re.MULTILINE,
)
_UNKNOWN_PROPERTY_SINGLE_RE = re.compile(r"^'(?P<field>[^']+)'\s+does not match any of the regexes:\s+'\^x-'")
_ADDITIONAL_PROPERTY_RE = re.compile(r"^Additional properties are not allowed \('(?P<field>[^']+)' was unexpected\)$")
_ADDITIONAL_PROPERTIES_MULTI_RE = re.compile(
    r"^Additional properties are not allowed \((?P<fields>(?:'[^']+'(?:,\s*)?)+) were unexpected\)$"
)
_REQUIRED_RE = re.compile(r"^'(?P<field>[^']+)' is a required property$")


def _field_path(path: str, field: str) -> str:
    if not path or path == "(root)":
        return field
    return f"{path}.{field}"


_IDENTITY_HINT = "an identity concern: declare an Identity infra row and bind it in the Flavour"
_PATH_HINTS = {
    **{f"spec.{key}": _IDENTITY_HINT for key in ("identity", "identities", "credential", "credentials")},
    "spec.implementation": "use spec.impl",
    "spec.impl.type": "use spec.impl.kind",
    "spec.infra_refs": "use workspace config or --infra-ref",
    "spec.infra_ref": "use workspace config or --infra-ref",
    "spec.runtime_refs": "use workspace config or --runtime-ref",
    "spec.runtime_ref": "use workspace config or --runtime-ref",
    "spec.infra_interceptors": "use workspace config",
    "spec.infra_interceptor": "use workspace config",
    "spec.execution": "configure RuntimeEngine via workspace runtime_refs or --runtime-ref",
    "spec.context_plugin": "use spec.assembler",
}


def _invalid_property(path: str, field: str, *, removed_keys: bool = True) -> str:
    """``<path>.<field> is not a valid property``, with the hint for a key that was renamed or removed."""
    full = _field_path(path, field)
    msg = f"{full} is not a valid property"
    extra = _PATH_HINTS.get(full) or (hint_for_removed_experiment_key(field) if removed_keys else "")
    return f"{msg} ({extra})" if extra else msg


def _agent_patch_keys() -> list[str]:
    import yaml
    from mas.ctl.validate.schemas import schema_root

    fragment = schema_root() / "runtime" / "fragments" / "agent-patch.schema.yaml"
    return list(yaml.safe_load(fragment.read_text(encoding="utf-8"))["properties"])


def _mas_agents_patch_message(err: Any, path: str) -> str | None:
    """``patch.agents`` of a MAS overlay with a key an agent patch does not take (``models``, for one)."""
    instance = getattr(err, "instance", None)
    if not path.endswith("patch.agents") or not isinstance(instance, dict):
        return None
    allowed = _agent_patch_keys()
    bad: list[str] = []
    for agent_id, patch in instance.items():
        if isinstance(patch, dict) and not str(agent_id).startswith("$"):
            bad += [f"{agent_id}.{key}" for key in patch if key not in allowed and key not in ("spec", "ref")]
    if not bad:
        return None
    return (
        f"{path}: {', '.join(bad)} cannot be patched on a MAS overlay. "
        f"Allowed keys per agent: {', '.join(allowed)}. "
        "To patch anything else (models, ...) use an overlay with `target.kind: Agent` and `target.name: <agent id>`"
    )


def humanize_schema_error(err: Any) -> str:
    """Translate jsonschema defaults into plain invalid-field messages."""
    message = str(getattr(err, "message", err) or "")
    path = ".".join(str(p) for p in getattr(err, "path", ()) or ()) or "(root)"

    if getattr(err, "validator", "") == "oneOf" and (found := _mas_agents_patch_message(err, path)):
        return found

    m = _UNKNOWN_PROPERTY_SINGLE_RE.match(message)
    if m:
        return _invalid_property(path, m.group("field"), removed_keys=False)

    m = _UNKNOWN_PROPERTY_RE.match(message)
    if m:
        fields = re.findall(r"'([^']+)'", m.group("fields"))
        if len(fields) == 1:
            return _invalid_property(path, fields[0], removed_keys=False)
        joined = ", ".join(_field_path(path, name) for name in fields)
        return f"{joined} are not valid properties"

    m = _ADDITIONAL_PROPERTY_RE.match(message)
    if m:
        return _invalid_property(path, m.group("field"))

    m = _ADDITIONAL_PROPERTIES_MULTI_RE.match(message)
    if m:
        fields = re.findall(r"'([^']+)'", m.group("fields"))
        if len(fields) == 1:
            return _invalid_property(path, fields[0])
        joined = ", ".join(_field_path(path, name) for name in fields)
        return f"{joined} are not valid properties"

    m = _REQUIRED_RE.match(message)
    if m:
        return f"{_field_path(path, m.group('field'))} is required"

    return message
