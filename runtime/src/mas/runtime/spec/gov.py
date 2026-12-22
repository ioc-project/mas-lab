#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pure spec parsers for agent governance — runtime-owned, no ctl dependency."""

from __future__ import annotations

import inspect
import math
from dataclasses import dataclass, field
from typing import Any

from mas.runtime.spec.obs import SpecBindingError


@dataclass(frozen=True)
class GovernanceBinding:
    """Governance plugin list + derived kernel fields."""

    plugins: list[str] = field(default_factory=list)
    plugin_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    hitl_on_tool: bool | None = None
    hitl_on_tool_result: bool | None = None
    gov_policy_profile: str | None = None
    gov_block_destructive: bool | None = None
    gov_trigger_destructive: bool | None = None
    gov_ingress_profile: str | None = None
    enable_memory_egress: bool | None = None
    enable_transport_egress: bool | None = None
    max_cot_pass: int | None = None
    max_gov_retries: int | None = None
    hitl_mode: str | None = None
    hitl_responder: dict[str, Any] | None = None
    hitl_once_per_turn: bool | None = None
    policies: list[dict[str, Any]] = field(default_factory=list)
    active_profile: str | None = None
    error_recovery_plugin: str | None = None
    backtrack: dict[str, Any] | None = None
    error_policy: dict[str, Any] | None = None
    ingress_plugins: list[dict[str, Any]] = field(default_factory=list)


def plugin_priority(cfg: dict[str, Any]) -> int:
    """A plugin attachment's ``priority`` (higher first, default 0). Anything but an integer is refused."""
    raw = cfg.get("priority", 0)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise SpecBindingError(f"priority must be an integer, got {raw!r}")
    return raw


def _parse_gov_plugin_list(
    items: list[Any],
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    configs: dict[str, dict[str, Any]] = {}
    for item in items:
        if isinstance(item, str):
            name = item.strip()
            configs[name] = {}
        elif isinstance(item, dict):
            for raw_name, cfg in item.items():
                name = str(raw_name).strip()
                configs[name] = dict(cfg) if isinstance(cfg, dict) else {}
        else:
            raise SpecBindingError(f"governance list entries must be str or dict, got {type(item).__name__}")
    plugins = sorted(configs, key=lambda name: (-plugin_priority(configs[name]), name))
    return plugins, configs


def parse_gov_spec(raw: list | None) -> GovernanceBinding:
    """Parse ``spec.governance`` — a set of plugins.

    Same-transition order is each attachment's ``priority`` (higher first,
    default 0; same priority is the plugin id). A later stanza for the same
    id replaces the earlier config.
    """
    if raw is None:
        return GovernanceBinding()

    if not isinstance(raw, list):
        raise SpecBindingError(
            f"spec.governance must be a plugin list, got {type(raw).__name__}. "
            "Wrap kernel fields in a plugin stanza, e.g. "
            "governance: [{sample_governance: {hitl_on_tool: true}}]"
        )

    plugins, configs = _parse_gov_plugin_list(raw)
    flat: dict[str, Any] = {}
    policies: list[dict[str, Any]] = []
    ingress_plugins: list[dict[str, Any]] = []
    for cfg in configs.values():
        for key, value in cfg.items():
            if key == "policies" and isinstance(value, list):
                policies.extend(p for p in value if isinstance(p, dict))
            elif key == "ingress_plugins" and isinstance(value, list):
                ingress_plugins.extend(p for p in value if isinstance(p, dict))
            elif key not in {"policies", "ingress_plugins", "profiles"}:
                flat.setdefault(key, value)
    return GovernanceBinding(
        plugins=plugins,
        plugin_configs=configs,
        hitl_on_tool=flat.get("hitl_on_tool"),
        hitl_on_tool_result=flat.get("hitl_on_tool_result"),
        gov_policy_profile=flat.get("gov_policy_profile"),
        gov_block_destructive=flat.get("gov_block_destructive"),
        gov_trigger_destructive=flat.get("gov_trigger_destructive"),
        gov_ingress_profile=flat.get("gov_ingress_profile"),
        enable_memory_egress=flat.get("enable_memory_egress"),
        enable_transport_egress=flat.get("enable_transport_egress"),
        max_cot_pass=flat.get("max_cot_pass"),
        max_gov_retries=flat.get("max_gov_retries"),
        hitl_mode=str(flat["hitl_mode"]) if flat.get("hitl_mode") is not None else None,
        hitl_responder=_hitl_responder_params(flat.get("hitl_responder")),
        hitl_once_per_turn=flat.get("hitl_once_per_turn"),
        policies=policies,
        active_profile=flat.get("active_profile"),
        error_recovery_plugin=(
            str(flat["error_recovery_plugin"]) if flat.get("error_recovery_plugin") is not None else None
        ),
        backtrack=flat.get("backtrack"),
        error_policy=flat.get("error_policy") if isinstance(flat.get("error_policy"), dict) else None,
        ingress_plugins=ingress_plugins,
    )


def _hitl_responder_params(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    return dict(raw)


def constructor_kwargs(plugin_cls: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """Drop config a plugin cannot accept.

    ``priority`` orders attachments on a transition; it is not a constructor
    field. ``spec.governance.backtrack`` mixes plugin tuning (``repeat_threshold``)
    with session-level policy the controller enforces
    (``max_backtracks_per_session``, ``steps``, ``on_cap_reached``), so the
    whole dict cannot be splatted into every recovery plugin.
    """
    cfg = {key: value for key, value in cfg.items() if key != "priority"}
    try:
        params = inspect.signature(plugin_cls).parameters
    except (TypeError, ValueError):
        return dict(cfg)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(cfg)
    return {key: value for key, value in cfg.items() if key in params}


def build_kernel_config(
    binding: GovernanceBinding,
    *,
    pattern_plugin_id: str = "",
    agent_spec: dict[str, Any] | None = None,
    agent_id: str = "",
    manifest_dir: Any | None = None,
) -> Any:
    """Instantiate governance plugins and build a KernelConfig from a GovernanceBinding.

    The only function that turns a GovernanceBinding into instantiated
    governance plugins — mirrors mas.runtime.driver.obs_sinks's role for
    observability. ctl/session/manifest_config.py::kernel_config_from_manifest
    (deprecated) delegates here rather than duplicating plugin resolution.
    """
    from mas.runtime.agent_defaults import default_pattern_plugin_id
    from mas.runtime.contracts.governance import GovernancePlugin, GovTransitionFilter
    from mas.runtime.edge.gov_chain import GovernancePluginChain, RegisteredIngressPlugin, ingress_hitl_rule
    from mas.runtime.kernel.config import KernelConfig
    from mas.runtime.registry import get_registry

    def _instantiate(name: str, cfg: dict[str, Any]) -> GovernancePlugin | None:
        """Resolve *name* to a registered governance plugin class and build it.

        No plugin is ever named here: every governance plugin goes through the same registry
        lookup by the name the spec gives. A name that is not registered as a governance
        plugin is an error.
        """
        variant = get_registry().resolve_by_type("governance", name)
        if variant is None:
            raise SpecBindingError(f"governance plugin {name!r} is not registered as a governance plugin")
        plugin_cls = variant.load_class()
        return plugin_cls(**constructor_kwargs(plugin_cls, cfg))

    def _ingress_sort_key(entry: RegisteredIngressPlugin) -> tuple[int, str]:
        name = getattr(entry.plugin, "plugin_id", None) or type(entry.plugin).__name__
        return (-entry.priority, str(name))

    egress_plugins: list[GovernancePlugin] = []
    ingress_entries: list[RegisteredIngressPlugin] = []

    for name in binding.plugins:
        plugin_cfg = dict(binding.plugin_configs.get(name) or {})
        priority = plugin_priority(plugin_cfg)
        plugin_cfg.pop("priority", None)
        plugin_cfg.pop("error_recovery_plugin", None)
        plugin_cfg.pop("backtrack", None)
        plugin_cfg.pop("error_policy", None)
        if manifest_dir is not None:
            plugin_cfg.setdefault("manifest_dir", str(manifest_dir))
        plugin = _instantiate(name, plugin_cfg)
        if plugin is not None:
            egress_plugins.append(plugin)
            entry = ingress_hitl_rule(plugin, plugin_cfg, priority=priority)
            if entry is not None:
                ingress_entries.append(entry)

    if len(egress_plugins) == 1:
        egress_plugin: GovernancePlugin | None = egress_plugins[0]
    elif len(egress_plugins) > 1:
        egress_plugin = GovernancePluginChain(egress_plugins)
    else:
        egress_plugin = None

    kwargs: dict[str, Any] = {
        "pattern_plugin_id": pattern_plugin_id or default_pattern_plugin_id(),
        "agent_spec": agent_spec,
        "agent_id": agent_id or "",
    }
    if egress_plugin is not None:
        kwargs["egress_governance_plugin"] = egress_plugin
    ceilings = _legacy_budget_ceilings(agent_spec)
    if ceilings:
        # Not part of the chain: the default policy still runs and the ceiling holds with governance off.
        try:
            kwargs["admission_plugins"] = (_instantiate("budget", {**ceilings, "on_exceeded": "respond"}),)
        except SpecBindingError as exc:
            raise SpecBindingError("spec.budget requires the budget@v1 governance plugin; it is not installed") from exc
    for key, value in (
        ("gov_trigger_destructive", binding.gov_trigger_destructive),
        ("hitl_on_tool", binding.hitl_on_tool),
        ("hitl_on_tool_result", binding.hitl_on_tool_result),
        ("hitl_once_per_turn", binding.hitl_once_per_turn),
        ("enable_memory_egress", binding.enable_memory_egress),
        ("enable_transport_egress", binding.enable_transport_egress),
        ("max_cot_pass", binding.max_cot_pass),
        ("max_gov_retries", binding.max_gov_retries),
    ):
        if value is not None:
            kwargs[key] = value

    recovery_entry: RegisteredIngressPlugin | None = None
    if binding.error_recovery_plugin:
        recovery_cfg = dict(binding.backtrack or {})
        plugin_cfg = dict(binding.plugin_configs.get(binding.error_recovery_plugin) or {})
        recovery_cfg.update(plugin_cfg)
        if binding.error_policy:
            recovery_cfg.setdefault("error_policy", binding.error_policy)
        recovery_plugin = _instantiate(
            binding.error_recovery_plugin,
            recovery_cfg,
        )
        if recovery_plugin is None:
            raise SpecBindingError(
                f"spec.governance.error_recovery_plugin {binding.error_recovery_plugin!r} was not found"
            )
        recovery_entry = RegisteredIngressPlugin(
            plugin=recovery_plugin,
            filter=GovTransitionFilter(hook="ingress", response_kind=("ERROR",)),
            chain="stop",
            priority=plugin_priority(plugin_cfg),
        )

    default_policy = _default_policy(binding, _instantiate)
    if default_policy is not None and not egress_plugins:
        kwargs["egress_governance_plugin"] = default_policy

    # Extend the ingress chain with explicitly declared ingress-only plugins.
    # Same-transition order is priority (higher first), not recovery-first.
    chain = list(ingress_entries)
    if recovery_entry is not None:
        chain.append(recovery_entry)
    for entry in binding.ingress_plugins:
        name = str(entry.get("type") or entry.get("name")).strip()
        chain_mode = entry.get("chain", "stop")
        plugin_cfg = {
            key: value
            for key, value in entry.items()
            if key not in {"type", "name", "chain", "response_kind", "priority"}
        }
        plugin = _instantiate(name, plugin_cfg)
        if plugin is None:
            raise SpecBindingError(f"ingress governance plugin {name!r} was not found")
        raw_kinds = entry.get("response_kind", "TOOL_RESULT")
        kinds = (raw_kinds.strip(),) if isinstance(raw_kinds, str) else tuple(str(k).strip() for k in raw_kinds)
        chain.append(
            RegisteredIngressPlugin(
                plugin=plugin,
                filter=GovTransitionFilter(hook="ingress", response_kind=kinds),
                chain=chain_mode,
                priority=plugin_priority(entry),
            )
        )
    chain.sort(key=_ingress_sort_key)
    if default_policy is not None:
        # The last rule of the ingress chain: the return no other plugin took is judged by the default policy.
        chain.append(RegisteredIngressPlugin(plugin=default_policy, chain="stop"))
    if chain:
        kwargs["ingress_governance_plugins"] = chain

    # parallel_tool_calls is not part of GovernanceBinding; caller sets via RuntimeEngine
    return KernelConfig(**kwargs)


_POLICY_KEYS = ("gov_policy_profile", "gov_block_destructive", "gov_ingress_profile", "hitl_on_tool")


def _default_policy(binding: GovernanceBinding, instantiate: Any) -> Any | None:
    """The default governance policy of this spec: the plugin the registry names under ``governance_policy``, made from
    the flat keys of ``spec.governance`` (the same ``setdefault`` rule as the rest of the binding). It is the only
    egress rule of a spec that lists no governance plugin, and the last rule of the ingress chain.

    ``None`` when no library provides it and the spec asks nothing of it.
    """
    from mas.runtime.registry import get_registry

    params = {key: getattr(binding, key) for key in _POLICY_KEYS if getattr(binding, key) is not None}
    if binding.policies:
        params["policies"] = binding.policies
    name = get_registry().default_for("governance_policy")
    if not name or get_registry().resolve_by_type("governance", name) is None:
        if params:
            raise SpecBindingError(
                f"spec.governance sets {', '.join(sorted(params))}, which the default governance policy answers; "
                "no library provides it (install mas-library-standard)"
            )
        return None
    return instantiate(name, params)


_BUDGET_KEYS = ("max_llm_calls", "max_tool_calls")


def _legacy_ceiling(key: str, value: Any) -> int | None:
    """One ``spec.budget`` ceiling as it always applied: a call is allowed while ``calls < ceiling``.

    ``True`` allowed one call, ``3.0`` three, ``2.5`` three, a negative one none. Those keep working
    (the value is coerced, and a warning is logged once). Anything that never meant a number raises.
    ``None`` is no ceiling.
    """
    from mas.runtime.deprecation import warn_deprecated_once

    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, (bool, int)):
        coerced = max(int(value), 0)
    elif isinstance(value, float):
        if math.isinf(value) and value > 0:
            return None
        coerced = 0 if math.isnan(value) or math.isinf(value) else max(math.ceil(value), 0)
    else:
        raise SpecBindingError(f"spec.budget.{key} must be a number, got {value!r}")
    warn_deprecated_once(
        "manifest.agent.budget-value",
        f"spec.budget.{key} is {value!r}; it applies as {coerced}.",
        key=key,
    )
    return coerced


def _legacy_budget_ceilings(agent_spec: dict[str, Any] | None) -> dict[str, int]:
    """The ceilings of Agent ``spec.budget``, shipped in v0.2.0 and still enforced, as ``budget`` plugin config."""
    raw = agent_spec.get("budget") if isinstance(agent_spec, dict) else None
    if not isinstance(raw, dict):
        return {}
    ceilings: dict[str, int] = {}
    for key in _BUDGET_KEYS:
        value = _legacy_ceiling(key, raw.get(key))
        if value is not None:
            ceilings[key] = value
    if not ceilings:
        return {}
    from mas.runtime.deprecation import warn_deprecated_once

    warn_deprecated_once("manifest.agent.budget", "It is still enforced.")
    return ceilings


__all__ = ["GovernanceBinding", "SpecBindingError", "build_kernel_config", "parse_gov_spec"]
