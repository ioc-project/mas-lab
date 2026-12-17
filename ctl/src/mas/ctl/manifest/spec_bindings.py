#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Parse agent spec contract bindings — strict v2 shapes only.

Allowed binding keys are generated from JSON Schema
(``scripts/gen_schema_artifacts.py`` → ``mas.runtime.spec.schema_bindings_generated``).
This module adds semantic checks that schema alone does not express (integer ranges,
nested object key sets).

Cardinality-one fields (string shorthand or `{type, ref, params}`): ``design_pattern``,
``context_manager``, ``assembler``, ``llm``, ``memory``.

Multi-cardinality fields (list): ``observability`` (sequence), ``tools``,
``skills``, ``governance`` (chain — see governance-binding.schema.yaml).

Observability is a **sequence** (every plugin sees every event).
Governance is an **iptables-style chain** (BLOCK stops and returns the
error; ALLOW passes to the next plugin)::

    governance:
      - sample_governance:
          hitl_on_tool: true
          hitl_on_tool_result: true
          hitl_mode: interactive
"""

from __future__ import annotations

from typing import Any

# ObservabilityBinding and GovernanceBinding now live in the runtime — import
# and re-export so all existing ctl importers continue to work unchanged.
from mas.runtime.boundary.obs.binding import ObservabilityBinding
from mas.runtime.spec.checkpoint import parse_checkpoint_policy
from mas.runtime.spec.gov import GovernanceBinding


class SpecBindingError(ValueError):
    """Manifest spec binding shape violates v2 contract."""


def normalize_obs_plugin(name: str) -> str:
    """Return trimmed plugin id — hyphens normalized to underscores."""
    return (name or "").strip().replace("-", "_")


def resolve_manifest_cfg_value(cfg: dict[str, Any], key: str, *, default: str = "") -> str:
    """Return the inline manifest config value. Secrets are SecretRef objects, not env names."""
    direct = cfg.get(key)
    if direct is not None and str(direct).strip():
        return str(direct).strip()
    return default


def parse_observability(raw: Any) -> ObservabilityBinding:
    """Parse ``spec.observability`` — must be a list or absent."""
    from mas.runtime.spec.obs import SpecBindingError as RuntimeObsError
    from mas.runtime.spec.obs import parse_obs_spec

    try:
        return parse_obs_spec(raw)
    except RuntimeObsError as exc:
        raise SpecBindingError(str(exc)) from exc


def parse_governance(raw: Any) -> GovernanceBinding:
    """Parse ``spec.governance`` — plugin list only (see governance-binding.schema.yaml)."""
    from mas.runtime.spec.gov import SpecBindingError as RuntimeSpecBindingError
    from mas.runtime.spec.gov import parse_gov_spec

    try:
        return parse_gov_spec(raw)
    except RuntimeSpecBindingError as exc:
        raise SpecBindingError(str(exc)) from exc


def parse_loop(raw: Any) -> None:
    """``spec.loop``: ``type`` names a registered ``agent_loop`` plugin (the shape is the agent schema's)."""
    if raw is None:
        return
    name = (raw if isinstance(raw, str) else str(raw.get("type") or "")).strip()
    from mas.runtime.registry import get_registry

    if get_registry().resolve_by_type("agent_loop", name) is None:
        raise SpecBindingError(f"spec.loop: {name!r} is not a registered agent_loop plugin")


_RECEIVE_PARAMS = {
    "when_busy": frozenset({"queue", "busy", "inject", "drop"}),
    "when_waiting": frozenset({"decline", "queue"}),
    "overflow": frozenset({"reject", "drop_oldest", "drop_newest"}),
    "merge": frozenset({"concat", "per_message", "latest"}),
}


def parse_receive_api(raw: Any) -> None:
    """``spec.communication.receive_api``: ``type`` names a registered plugin and ``params`` fit it."""
    if raw is None:
        return
    name = (raw if isinstance(raw, str) else str(raw.get("type") or "")).strip()
    from mas.runtime.registry import get_registry

    if get_registry().resolve_by_type("receive_api", name) is None:
        raise SpecBindingError(f"spec.communication.receive_api: {name!r} is not a registered receive API plugin")
    params = raw.get("params") if isinstance(raw, dict) else None
    if not isinstance(params, dict):
        return
    allowed_busy = _RECEIVE_PARAMS["when_busy"]
    info = get_registry().resolve_by_type("receive_api", name)
    if info is not None:
        allowed_busy = getattr(info.load_class(), "when_busy_allowed", allowed_busy)
    for key, allowed in _RECEIVE_PARAMS.items():
        chosen = allowed_busy if key == "when_busy" else allowed
        if key in params and params[key] not in chosen:
            raise SpecBindingError(f"spec.communication.receive_api.params.{key}: unknown value {params[key]!r}")


def parse_turn_end(raw: Any, spec: dict[str, Any] | None = None) -> None:
    """Validate ``spec.turn_end``: ``type`` (or the default) names an installed turn_end plugin whose ``params`` fit
    it, and its ``check`` passes over the agent's own address view."""
    if raw is None:
        return
    from mas.runtime.boundary.send_api import neighbors
    from mas.runtime.boundary.turn_end import FIELD, build_turn_end

    try:
        view = neighbors({"spec": spec or {}})  # the agent alone: its declared peers, when it has any
        build_turn_end(raw).check("", {"": view} if view.addresses else {}, spec)
    except ValueError as exc:
        raise SpecBindingError(f"{FIELD}: {exc}") from exc


def validate_agent_spec_bindings(spec: dict[str, Any] | None) -> None:
    """The binding checks a schema cannot make, on a spec the agent schema accepted: plugins that exist, their
    params, the checkpoint, the spawn tool and the turn end against the agent's peers."""
    if spec is None:
        return
    if "governance" in spec:
        parse_governance(spec["governance"])
    if "observability" in spec:
        parse_observability(spec["observability"])
    if "checkpoint" in spec:
        parse_checkpoint_policy(spec["checkpoint"])
    parse_loop(spec.get("loop"))
    communication = spec.get("communication")
    if isinstance(communication, dict):
        parse_receive_api(communication.get("receive_api"))
    parse_turn_end(spec.get("turn_end"), spec)


def parse_sink_from_deployment(deployment: dict | None) -> str | None:
    """Extract observability sink/backend ref from a deployment manifest."""
    if not deployment:
        return None
    spec = deployment.get("spec") or {}
    shared = spec.get("shared") or {}
    if isinstance(shared, dict):
        ref = shared.get("observability_ref") or shared.get("sink_ref")
        if ref:
            return str(ref)
    obs = spec.get("observability") or {}
    if isinstance(obs, dict):
        return obs.get("backend") or obs.get("sink_ref")
    return None
