#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Tests for SkillCatalogPlugin — ContextContract catalog emission."""

from __future__ import annotations

from pathlib import Path

import pytest
from mas.library.skills.plugins.sk_catalog import SkillCatalogPlugin, attach_skill_catalog_plugin
from mas.runtime.contracts.context_contract import ContextPlacement
from mas.runtime.contracts.session_handles import SessionHandles


def _skill_dir(tmp_path: Path, name: str, description: str, body: str = "## Body") -> Path:
    skill_dir = tmp_path / name
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description!r}\n---\n{body}\n",
        encoding="utf-8",
    )
    return skill_dir


def _manifest(skills: list[str]) -> dict:
    return {"spec": {"skills": skills}}


# ---------------------------------------------------------------------------
# collect_context
# ---------------------------------------------------------------------------


def test_catalog_emits_system_skills_part(tmp_path: Path):
    when_to_use = (
        'Use when reviewing Python. Call `activate_skill("code-review")` '
        "and follow the loaded instructions before answering."
    )
    _skill_dir(tmp_path, "code-review", when_to_use)
    manifest = _manifest(["code-review"])
    plugin = SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)

    parts = plugin.collect_context()
    assert len(parts) == 1
    part = parts[0]
    assert part.placement == ContextPlacement.SYSTEM_SKILLS
    assert part.pinned is True
    assert "code-review" in part.content
    assert when_to_use in part.content
    assert f"- **code-review**: {when_to_use}" in part.content
    assert "MUST call" not in part.content
    assert "Do not skip this tool call" not in part.content
    assert "unload=true" not in part.content


def test_catalog_mentions_unload_param_when_enabled(tmp_path: Path):
    _skill_dir(tmp_path, "code-review", "Use when reviewing.")
    plugin = SkillCatalogPlugin(
        manifest=_manifest(["code-review"]),
        base_dir=tmp_path,
        allow_unload=True,
    )
    content = plugin.collect_context()[0].content
    assert "activate_skill(name, unload=true)" in content


def test_catalog_skips_skill_without_leading_frontmatter(tmp_path: Path, caplog):
    import logging

    skill_dir = tmp_path / "late-fm"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "<!-- copyright -->\n---\nname: late-fm\ndescription: Too late.\n---\nBody.\n",
        encoding="utf-8",
    )
    manifest = _manifest(["late-fm"])
    with caplog.at_level(logging.WARNING, logger="agentskills"):
        plugin = SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)
    assert plugin.collect_context() == []
    assert any("name" in r.message or "not found" in r.message for r in caplog.records)


def test_catalog_empty_when_no_skills(tmp_path: Path):
    plugin = SkillCatalogPlugin(manifest=_manifest([]), base_dir=tmp_path)
    assert plugin.collect_context() == []


def test_catalog_rejects_missing_ref(tmp_path: Path):
    manifest = _manifest(["nonexistent-skill"])
    with pytest.raises(ValueError, match="nonexistent-skill"):
        SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)


def test_catalog_rejects_missing_ref_without_partial_registration(tmp_path: Path):
    _skill_dir(tmp_path, "present-skill", "A valid skill.")
    manifest = _manifest(["present-skill", "nonexistent-skill"])

    with pytest.raises(ValueError, match="nonexistent-skill"):
        SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)


def test_catalog_skips_skill_without_description(tmp_path: Path, caplog):
    import logging

    skill_dir = tmp_path / "nodesc"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: nodesc\n---\nBody.\n", encoding="utf-8")
    manifest = _manifest(["nodesc"])
    with caplog.at_level(logging.WARNING, logger="agentskills"):
        plugin = SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)
    assert plugin.collect_context() == []
    # agentskills.discovery logs when description is missing
    assert any("description" in r.message for r in caplog.records)


def test_catalog_multiple_skills(tmp_path: Path):
    _skill_dir(tmp_path, "skill-a", "Skill A description.")
    _skill_dir(tmp_path, "skill-b", "Skill B description.")
    manifest = _manifest(["skill-a", "skill-b"])
    plugin = SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)

    parts = plugin.collect_context()
    assert len(parts) == 1
    content = parts[0].content
    assert "skill-a" in content
    assert "skill-b" in content
    assert "Skill A description" in content
    assert "Skill B description" in content


def test_registry_populated(tmp_path: Path):
    _skill_dir(tmp_path, "my-skill", "Does something.")
    manifest = _manifest(["my-skill"])
    plugin = SkillCatalogPlugin(manifest=manifest, base_dir=tmp_path)

    assert len(plugin.registry) == 1
    rec = plugin.registry.get("my-skill")
    assert rec is not None
    assert rec.name == "my-skill"
    assert rec.description == "Does something."
    assert rec.path.name == "SKILL.md"


# ---------------------------------------------------------------------------
# attach_skill_catalog_plugin
# ---------------------------------------------------------------------------


class _FakeCtx:
    def __init__(self):
        self.handles = SessionHandles()


def test_attach_populates_ctx(tmp_path: Path):
    _skill_dir(tmp_path, "my-skill", "Does something.")
    ctx = _FakeCtx()
    manifest = _manifest(["my-skill"])

    plugin = attach_skill_catalog_plugin(ctx, manifest, tmp_path)

    assert plugin is not None
    # Plugin registered in plugin_collection (catalog + activated-skills plugin)
    assert hasattr(ctx, "plugin_collection")
    assert len(ctx.plugin_collection) == 2  # SkillCatalogPlugin + ActivatedSkillsContextPlugin
    assert ctx.handles.skill_registry is not None
    assert ctx.handles.skill_registry is plugin.registry
    assert ctx.handles.activated_skills_plugin is not None


def test_attach_returns_none_when_no_skills(tmp_path: Path):
    ctx = _FakeCtx()
    result = attach_skill_catalog_plugin(ctx, _manifest([]), tmp_path)
    assert result is None
    assert not hasattr(ctx, "plugin_collection")


def test_attach_rejects_missing_refs(tmp_path: Path):
    ctx = _FakeCtx()
    with pytest.raises(ValueError, match="ghost"):
        attach_skill_catalog_plugin(ctx, _manifest(["ghost"]), tmp_path)


def test_catalog_cuts_a_long_description_with_an_ellipsis(tmp_path: Path):
    from mas.library.skills.plugins.sk_catalog import MAX_CATALOG_DESCRIPTION_CHARS

    _skill_dir(tmp_path, "long-skill", "word " * 50_000)
    _skill_dir(tmp_path, "other-skill", "short one")
    plugin = SkillCatalogPlugin(manifest=_manifest(["long-skill", "other-skill"]), base_dir=tmp_path)
    text = plugin.collect_context()[0].content
    line = next(ln for ln in text.splitlines() if ln.startswith("- **long-skill**"))
    assert line.endswith("…")
    assert len(line) <= len("- **long-skill**: ") + MAX_CATALOG_DESCRIPTION_CHARS
    assert "other-skill" in text
