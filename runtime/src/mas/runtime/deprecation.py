#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The deprecation registry: one row per spelling, flag or behaviour MAS Lab still accepts but means to drop.

Every warning about a deprecated thing reads its text from here, and ``docs/references/deprecations.md`` is
generated from here. A row says what is deprecated, what replaces it, the version that deprecated it
(``since``) and the first version that no longer accepts it (``removal``). A test fails when the installed
version reaches a ``removal`` whose row is still here: delete the old code and the row together.

Adding a deprecation is one :class:`Deprecation` row below and one :func:`warn_deprecated_once` call at the
place that still accepts the old form.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger("mas.runtime")

#: The release that introduced these deprecations.
V03 = "0.3"
#: The first release that no longer accepts them.
V05 = "0.5"


@dataclass(frozen=True)
class Deprecation:
    """One deprecated thing. ``removal=None`` means it is kept on purpose and has no removal date."""

    id: str
    area: str  # manifest | flag | plugin | lab | api
    what: str
    replacement: str
    since: str = V03
    removal: str | None = V05
    docs: str = ""  # a docs path such as ``manifests/infra.md#pipeline``

    def message(self, detail: str = "") -> str:
        """``Deprecated since 0.3, removed in 0.5: <what>. <Replacement>.``, then *detail* (where it was seen)."""
        when = (
            f"since {self.since}, removed in {self.removal}"
            if self.removal
            else f"since {self.since}, no removal planned"
        )
        use = self.replacement[:1].upper() + self.replacement[1:]
        return " ".join(part for part in (f"Deprecated {when}: {self.what}. {use}.", detail) if part)


def _rows(*rows: Deprecation) -> dict[str, Deprecation]:
    table: dict[str, Deprecation] = {}
    for row in rows:
        if row.id in table:
            raise ValueError(f"duplicate deprecation id {row.id!r}")
        table[row.id] = row
    return table


DEPRECATIONS: dict[str, Deprecation] = _rows(
    # ── CLI flags ────────────────────────────────────────────────────────────
    Deprecation(
        "flag.events",
        "flag",
        "--events/--no-events",
        "use --control native or --control off",
        docs="cli/observability.md",
    ),
    Deprecation(
        "flag.events-file",
        "flag",
        "--events-file",
        "use --run-dir DIR; the log is DIR/traces/events.jsonl",
        docs="cli/observability.md",
    ),
    Deprecation(
        "flag.events-stderr",
        "flag",
        "--events-stderr",
        "use --run-dir DIR and follow DIR/traces/events.jsonl",
        docs="cli/observability.md",
    ),
    Deprecation(
        "flag.events-format",
        "flag",
        "--events-format",
        "use --control native, otel or native-otel",
        docs="cli/observability.md",
    ),
    Deprecation("flag.bind", "flag", "--bind", "use --connect", docs="cli/mas-ctl.md"),
    # ── Agent, MAS, Flavour and workflow manifests ───────────────────────────
    Deprecation(
        "manifest.agent.control-keys",
        "manifest",
        "spec.observability and spec.governance on an Agent or MAS",
        "put them in a kind: Control document that a Flavour attaches (spec.control)",
        docs="manifests/control.md",
    ),
    Deprecation(
        "manifest.agent.budget",
        "manifest",
        "Agent spec.budget",
        "name the budget plugin in a kind: Control spec.governance",
        docs="manifests/control.md",
    ),
    Deprecation(
        "manifest.agent.budget-value",
        "manifest",
        "a spec.budget ceiling that is not a whole number of calls",
        "use a whole number of calls",
        docs="manifests/control.md",
    ),
    Deprecation(
        "manifest.agent.control-unread",
        "manifest",
        "spec.control.budget and spec.control.rate_limiter",
        "remove them: no plugin reads them",
        docs="manifests/control.md",
    ),
    Deprecation(
        "manifest.agent.control-pipeline",
        "manifest",
        "spec.control.retry and spec.control.circuit_breaker",
        "list a retry or circuit_breaker layer on the infra pipeline",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    Deprecation(
        "manifest.agent.tools-kind-system",
        "manifest",
        "{kind: system, name: X} in spec.tools",
        "list X in spec.system_plugins (its params become the plugin settings)",
        docs="manifests/system-plugins.md#deprecated-spellings",
    ),
    Deprecation(
        "manifest.flavour.ignored-keys",
        "manifest",
        "spec.agent_comm, tools, telemetry, observability and a control mapping on a Flavour",
        "remove them: nothing reads them",
        docs="manifests/flavour.md",
    ),
    Deprecation(
        "manifest.workflow.dispatch",
        "manifest",
        "dispatch on a workflow node",
        "remove it: the model chooses parallel tool calls",
        docs="manifests/mas.md",
    ),
    Deprecation(
        "manifest.workflow.delegates-to",
        "manifest",
        "delegates_to on a workflow node",
        "use the send tool and peers",
        removal=None,
        docs="manifests/mas.md",
    ),
    Deprecation(
        "models.reasoning-effort",
        "manifest",
        "reasoning_effort on a model row",
        "use reasoning.effort",
        docs="manifests/llm-reasoning.md",
    ),
    # ── Infra manifests, pipelines and endpoints ─────────────────────────────
    Deprecation(
        "infra.usage",
        "manifest",
        "usage: use, deploy or use-and-deploy on an endpoint or tool server",
        "use connect, listen or [connect, listen]",
        docs="manifests/infra.md#usage",
    ),
    Deprecation(
        "infra.pipeline.middleware-key",
        "manifest",
        "middleware: NAME on a pipeline step",
        "use layer: NAME",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    Deprecation(
        "infra.pipeline.applies-to",
        "manifest",
        "applies_to on a pipeline step",
        "use for",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    Deprecation(
        "infra.pipeline.interceptors",
        "manifest",
        "spec.interceptors (infra) and infra_interceptors (workspace)",
        "use spec.pipeline and the workspace middleware key",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    Deprecation(
        "infra.layer-base",
        "plugin",
        "a layer class that does not derive from LayerBase",
        "derive from mas.runtime.layers.LayerBase",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    # ── Plugins ──────────────────────────────────────────────────────────────
    Deprecation(
        "plugin.type-layer",
        "plugin",
        "plugin types infra_middleware and circuit_breaker",
        "register the plugin as type layer",
        docs="plugins-reference.md#deprecated-plugin-types",
    ),
    Deprecation(
        "plugin.type-system-tool",
        "plugin",
        "plugin type system_tool",
        "register the plugin as type system_plugin",
        docs="manifests/system-plugins.md#deprecated-spellings",
    ),
    Deprecation(
        "plugin.alias",
        "plugin",
        "a deprecated plugin alias",
        "use the plugin's name or its versioned name",
        docs="plugins-reference.md",
    ),
    Deprecation(
        "plugin.name",
        "plugin",
        "a deprecated system plugin name",
        "use the plugin's current name",
        docs="manifests/system-plugins.md#deprecated-spellings",
    ),
    Deprecation(
        "plugin.llm-provider-cache",
        "plugin",
        "llm_provider kind cache",
        "use the llm_cache layer",
        docs="manifests/llm-cache.md",
    ),
    Deprecation(
        "api.system-tools-argument",
        "api",
        "the system_tools= argument of the host loaders",
        "pass system_plugins=",
        docs="manifests/system-plugins.md#deprecated-spellings",
    ),
    Deprecation(
        "api.override-interceptors",
        "flag",
        "--override address spec.interceptors[middleware=X]",
        "use spec.pipeline[layer=X]",
        docs="manifests/infra.md#deprecated-spellings",
    ),
    # ── Lab: experiment, dataset and pipeline shapes ─────────────────────────
    Deprecation(
        "experiment.mas",
        "lab",
        "experiment.mas",
        "use application: {app|manifest, configs_dir}",
        docs="manifests/experiment.md#applications",
    ),
    Deprecation(
        "lab.mas",
        "lab",
        "lab.mas in lab-config.yaml",
        "use lab.applications: [{app|manifest, configs_dir}]",
        docs="manifests/experiment.md#applications",
    ),
    Deprecation(
        "experiment.applications",
        "lab",
        "experiment.applications",
        "use application: {app|manifest, configs_dir}",
        docs="manifests/experiment.md#applications",
    ),
    Deprecation(
        "experiment.application_post",
        "lab",
        "application.post",
        "use the experiment-level post: (matches CLI --depth exp)",
        docs="manifests/experiment.md",
    ),
    Deprecation(
        "experiment.test_key",
        "lab",
        "experiment.test",
        "use item: (matches CLI --item)",
        docs="manifests/experiment.md",
    ),
    Deprecation(
        "experiment.execution",
        "lab",
        "the execution key of an experiment",
        "use experiment.design, experiment.schedule, experiment.executor, and experiment.bench_emulation",
        docs="manifests/experiment.md#design-vs-schedule",
    ),
    Deprecation(
        "experiment.output_schema",
        "lab",
        "experiment.output_schema",
        "use the df_schema of the plot steps and the files those steps write",
        docs="manifests/experiment.md",
    ),
    Deprecation(
        "experiment.design.one-factor-keys",
        "lab",
        "top-level couplings, vary, pin_scenarios and pin_items in an experiment design",
        "put them under design.params",
        docs="manifests/experiment.md#design",
    ),
    Deprecation(
        "experiment.design.mode",
        "lab",
        "design.mode",
        "use design.plugin and design.params",
        docs="manifests/experiment.md#design",
    ),
    Deprecation(
        "experiment.schedule.ordering",
        "lab",
        "schedule.ordering",
        "use schedule.plugin",
        docs="manifests/experiment.md#schedule",
    ),
    Deprecation(
        "experiment.schedule.executor",
        "lab",
        "schedule.executor",
        "use experiment.executor for timeout, workers, and runner, and experiment.retry for max_attempts",
        docs="manifests/experiment.md#executor",
    ),
    Deprecation(
        "dataset.legacy_item",
        "lab",
        "a dataset item in the legacy shape",
        "use inputs.user + expectations (Run Input Envelope)",
        docs="manifests/dataset-migration.md",
    ),
    Deprecation(
        "dataset.role_list_user",
        "lab",
        "inputs.user as [{role, content}]",
        "use a string or a list of strings",
        docs="manifests/dataset-migration.md",
    ),
    Deprecation(
        "dataset.bare_list",
        "lab",
        "a dataset file that is a bare list",
        "wrap the items in apiVersion/kind: Dataset and spec.items",
        docs="manifests/dataset.md#1-manifest-format",
    ),
    Deprecation(
        "dataset.legacy_expectations",
        "lab",
        "app- or tool-specific keys directly under expectations",
        "put them under expectations.details",
        docs="manifests/dataset-migration.md",
    ),
    Deprecation(
        "pipeline.output_dir_template",
        "lab",
        "{output_dir}/ in a pipeline step's output path",
        "use a relative path (results/trace_stats.csv) or omit the key for the step's default artifact",
        docs="manifests/pipeline.md#output-locations",
    ),
)


def deprecation(id: str) -> Deprecation:
    """The registry row for *id*. An unknown id is a bug in the caller, not a user error."""
    try:
        return DEPRECATIONS[id]
    except KeyError:
        raise KeyError(f"unknown deprecation id {id!r}; add it to mas.runtime.deprecation.DEPRECATIONS") from None


def deprecation_message(id: str, detail: str = "") -> str:
    """The standard warning text for *id*; *detail* says where it was seen."""
    return deprecation(id).message(detail)


_warned: set[tuple[str, str]] = set()


def warn_deprecated_once(id: str, detail: str = "", *, key: str = "") -> None:
    """Log the warning for *id* once per process for each distinct *key* (default: the detail)."""
    mark = (id, key or detail)
    if mark not in _warned:
        _warned.add(mark)
        logger.warning(deprecation_message(id, detail))


def warn_once(key: str, message: str) -> None:
    """Log *message* once per process for *key*. For warnings that are not deprecations."""
    mark = ("", key)
    if mark not in _warned:
        _warned.add(mark)
        logger.warning(message)


def reset_deprecation_warnings() -> None:
    """Test helper: allow every deprecation warning again."""
    _warned.clear()
