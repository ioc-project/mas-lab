#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""SkillCatalogPlugin — ContextContract context source for the SYSTEM_SKILLS band.

Progressive disclosure — tier 1: catalog of name + when-to-use from frontmatter.
Full bodies loaded on-demand via activate_skill (tier 2).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentskills import Discovery, SkillRecord, SkillRegistry, skill_refs_from_manifest
from mas.runtime.contracts.context_contract import (
    ContextContract,
    ContextPart,
)
from mas.runtime.state.fields import PluginState, Stateful, state_field

from ..lib.resolver import resolve_skill_path
from ..lib.session import SkillSessionState
from .skill_plugin_registry import SkillPluginRegistry, coerce_skill_impl

logger = logging.getLogger(__name__)

_CATALOG_INTRO = (
    "Listed skills show name and when-to-use from each skill's frontmatter. "
    "When a listed skill matches the task, call `activate_skill(name)` and "
    "follow the loaded body before the user-visible answer. "
)
_CATALOG_UNLOAD = (
    "To unpin a skill so it is no longer in force, call "
    "`activate_skill(name, unload=true)`. The catalog listing remains; prior "
    "tool results in the transcript are not rewritten. "
)
# A skill description longer than this is cut (with an ellipsis) in the catalog;
# the full text stays in the skill's own file.
MAX_CATALOG_DESCRIPTION_CHARS = 1024
_CATALOG_PATHS = (
    "Resolve relative paths in skill instructions against the skill's directory using `read_skill_file(skill, path)`."
)


class SkillCatalogPlugin(ContextContract):
    """Injects the skill catalog into SYSTEM_SKILLS."""

    def __init__(
        self,
        manifest: dict | None = None,
        base_dir: Path | None = None,
        *,
        impl: str = "native",
        allow_unload: bool = False,
        pulled: list[Any] | None = None,
    ) -> None:
        super().__init__()
        self.impl = coerce_skill_impl(impl)
        self.allow_unload = allow_unload
        self._pulled = list(pulled or [])
        self._registry = SkillRegistry()
        self._backend_plugin: Any | None = None
        self._catalog_text: str = ""
        if manifest and base_dir:
            self._build(manifest, base_dir)

    @property
    def registry(self) -> SkillRegistry:
        """Skill registry shared with SkillToolsPlugin."""
        return self._registry

    @property
    def backend_plugin(self) -> Any | None:
        """Selected backend plugin instance (for non-native adapters)."""
        return self._backend_plugin

    def collect_context(self) -> list[ContextPart]:
        """Return catalog ContextPart for SYSTEM_SKILLS."""
        if not self._catalog_text:
            return []
        return [ContextPart.skills(self._catalog_text, source="skills", section_id="skills/catalog")]

    def _build(self, manifest: dict, base_dir: Path) -> None:
        """Build catalog using agentskills.Discovery."""
        refs = skill_refs_from_manifest(manifest)
        if not refs:
            return
        _raise_for_missing_skill_refs(refs, base_dir, has_libraries=bool(self._pulled))

        local_refs = [ref for ref in refs if not str(ref).strip().startswith("@")]
        remote_refs = [str(ref).strip() for ref in refs if str(ref).strip().startswith("@")]

        if self.impl != "native":
            self._build_from_selected_impl(refs=local_refs, base_dir=base_dir)
            self._register_remote(remote_refs)
            registered_records = self._registry.all()
            if registered_records:
                self._catalog_text = _format_catalog(registered_records, allow_unload=self.allow_unload)
            return

        discovery = Discovery(
            manifest_skills=local_refs,
            base_dir=base_dir,
            client_name="mas-lab",
        )
        discovered_registry = discovery.discover()

        records = discovered_registry.all()
        for record in records:
            self._registry.register(record)

        self._register_remote(remote_refs)

        registered_records = self._registry.all()
        if not registered_records:
            return

        self._catalog_text = _format_catalog(registered_records, allow_unload=self.allow_unload)
        logger.debug(
            "SkillCatalogPlugin: built catalog with %d skill(s): %s",
            len(registered_records),
            [r.name for r in registered_records],
        )

    def _register_remote(self, remote_refs: list[str]) -> None:
        if not remote_refs:
            return
        from mas.library.skills.lib.remote import register_pulled_records

        if not self._pulled:
            raise ValueError("Declared skill(s) need an ArtifactLibraryRegistry: " + ", ".join(remote_refs))
        register_pulled_records(self._registry, self._pulled)

    def _build_from_selected_impl(self, refs: list[str], base_dir: Path) -> None:
        """Build catalog through selected SkillPlugin backend.

        Backends discover available skills; we keep only entries referenced by
        ``spec.skills`` to preserve the contract that the manifest controls
        which skills are visible to the model.
        """
        plugin = SkillPluginRegistry(impl=self.impl).get_plugin(base_dir=base_dir)
        discovered = plugin.discover(base_dir)
        selected_names = _declared_skill_names(refs)

        for name, meta in discovered.items():
            if selected_names and not _matches_declared_name(name, selected_names):
                continue
            skill_md = meta.path if meta.path.name == "SKILL.md" else (meta.path / "SKILL.md")
            self._registry.register(
                SkillRecord(
                    name=name,
                    description=meta.description,
                    path=skill_md,
                    compatibility=meta.compatibility,
                    license=meta.license,
                    allowed_tools=tuple(meta.allowed_tools or ()),
                )
            )

        self._backend_plugin = plugin
        records = self._registry.all()
        if not records:
            return

        self._catalog_text = _format_catalog(records, allow_unload=self.allow_unload)
        logger.debug(
            "SkillCatalogPlugin(%s): built catalog with %d skill(s): %s",
            self.impl,
            len(records),
            [r.name for r in records],
        )


@dataclass
class ActivatedSkillPin(PluginState):
    name: str = state_field("")
    body: str = state_field("")


@dataclass
class ActivatedSkillsState(PluginState):
    items: list[ActivatedSkillPin] = state_field(default_factory=list)


class ActivatedSkillsContextPlugin(ContextContract, Stateful):
    """Emits activated skill bodies as pinned SYSTEM_SKILLS ContextParts."""

    plugin_id = "skills-activated"
    USES = frozenset({"state.save", "state.restore"})  # the pinned skills join a checkpoint

    def __init__(self) -> None:
        super().__init__()
        self.state = ActivatedSkillsState()

    def add_activated(self, name: str, body: str) -> None:
        """Called by SkillToolsPlugin after first activation."""
        if any(item.name == name for item in self.state.items):
            return
        self.state.items.append(ActivatedSkillPin(name=name, body=body))

    def remove_activated(self, name: str) -> None:
        """Drop the pinned body so the skill is no longer in SYSTEM_SKILLS."""
        self.state.items = [item for item in self.state.items if item.name != name]

    def collect_context(self) -> list[ContextPart]:
        """Return all activated skill bodies as pinned ContextParts."""
        return [
            ContextPart.skills(
                content=f'<activated_skill name="{item.name}">\n{item.body}\n</activated_skill>',
                source=f"skills/{item.name}",
                section_id=f"skills/activated/{item.name}",
                priority=41 + index,
            )
            for index, item in enumerate(self.state.items)
        ]


def attach_skill_catalog_plugin(
    ctx: Any,
    manifest: dict | None,
    base_dir: Path | None,
    *,
    impl: str = "native",
    auto_load: bool = False,
    pin_activated: bool = True,
    allow_unload: bool = False,
    pulled: list[Any] | None = None,
) -> SkillCatalogPlugin | None:
    """Build and attach SkillCatalogPlugin to ctx."""
    if not manifest or not base_dir:
        return None
    if not skill_refs_from_manifest(manifest):
        return None

    plugin = SkillCatalogPlugin(
        manifest=manifest,
        base_dir=base_dir,
        impl=impl,
        allow_unload=allow_unload,
        pulled=pulled,
    )
    if not plugin.registry:
        return None

    from mas.library.standard.lib.context.plugin_collection import PluginCollection

    collection = getattr(ctx, "plugin_collection", None)
    if collection is None:
        ctx.plugin_collection = PluginCollection()
        collection = ctx.plugin_collection
    collection.register(plugin)

    activated_plugin = ActivatedSkillsContextPlugin()
    collection.register(activated_plugin)
    handles = ctx.handles
    handles.activated_skills_plugin = activated_plugin
    handles.skill_registry = plugin.registry
    if plugin.backend_plugin is not None:
        ctx.skill_backend_plugin = plugin.backend_plugin

    if not handles.skill_session_state:
        handles.skill_session_state = SkillSessionState()

    if auto_load:
        from agentskills import parse_skill_frontmatter

        for rec in plugin.registry.all():
            try:
                raw = rec.path.read_text(encoding="utf-8")
            except OSError:
                continue
            _meta, body = parse_skill_frontmatter(raw)
            handles.skill_session_state.mark_activated(rec.name, allowed_tools=tuple(rec.allowed_tools or ()))
            if pin_activated:
                activated_plugin.add_activated(rec.name, body)

    return plugin


def _format_catalog(records: list[SkillRecord], *, allow_unload: bool = False) -> str:
    """Render catalog: short header plus each skill's frontmatter description."""
    intro = _CATALOG_INTRO + (_CATALOG_UNLOAD if allow_unload else "") + _CATALOG_PATHS
    lines: list[str] = [
        "## Available Skills",
        "",
        intro,
        "",
    ]
    for rec in sorted(records, key=lambda item: item.name):
        # One line per skill: a line break in the description would start another entry.
        lines.append(f"- **{rec.name}**: {_bounded_description(rec.description)}")
    return "\n".join(lines)


def _bounded_description(description: Any) -> str:
    """One line of at most MAX_CATALOG_DESCRIPTION_CHARS characters, cut with an ellipsis."""
    text = " ".join(str(description).split())
    if len(text) <= MAX_CATALOG_DESCRIPTION_CHARS:
        return text
    return text[: MAX_CATALOG_DESCRIPTION_CHARS - 1].rstrip() + "\u2026"


def _declared_skill_names(refs: list[str]) -> set[str]:
    names: set[str] = set()
    for ref in refs:
        raw = str(ref).strip()
        if not raw or raw.startswith("@"):
            continue
        leaf = raw.split("/", 1)[-1]
        names.add(leaf)
        names.add(leaf.replace("-", "_"))
        names.add(leaf.replace("_", "-"))
    return names


def _matches_declared_name(name: str, selected: set[str]) -> bool:
    return name in selected or name.replace("-", "_") in selected or name.replace("_", "-") in selected


def _raise_for_missing_skill_refs(refs: list[str], base_dir: Path, *, has_libraries: bool = False) -> None:
    """Reject manifest skill references that have no local SKILL.md file."""
    missing = [
        str(ref)
        for ref in refs
        if str(ref).strip()
        and not str(ref).strip().startswith("@")
        and resolve_skill_path(str(ref), base_dir=base_dir) is None
        and not has_libraries
    ]
    if missing:
        raise ValueError("Declared skill(s) not found on disk: " + ", ".join(missing))
