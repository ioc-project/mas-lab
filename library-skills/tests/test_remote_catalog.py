#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest
from agentskills import SkillRecord, SkillRegistry
from mas.library.skills.lib.remote import register_pulled_records
from mas.library.skills.lib.resolver import resolve_skill_path
from mas.library.skills.plugins.sk_catalog import attach_skill_catalog_plugin
from mas.library.skills.plugins.sk_shell import RunSkillScriptPlugin
from mas.runtime.contracts.session_handles import SessionHandles


def _skill(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill\n---\n# {name}\n",
        encoding="utf-8",
    )
    scripts = folder / "scripts"
    scripts.mkdir()
    (scripts / "hello.py").write_text("print('hi')\n", encoding="utf-8")


def test_at_ref_is_skipped_by_local_resolver(tmp_path: Path) -> None:
    assert resolve_skill_path("@team/pdf-tools", base_dir=tmp_path) is None


def test_selector_on_local_name_still_finds_folder(tmp_path: Path) -> None:
    _skill(tmp_path, "pdf-tools")
    found = resolve_skill_path("pdf-tools@1.2.0", base_dir=tmp_path)
    assert found is not None
    assert found.parent.name == "pdf-tools"


def test_remote_skill_scripts_are_refused(tmp_path: Path) -> None:
    registry = SkillRegistry()
    (tmp_path / "SKILL.md").write_text("---\nname: pdf\ndescription: x\n---\n", encoding="utf-8")
    registry.register(
        SkillRecord(
            name="pdf",
            description="x",
            path=tmp_path / "SKILL.md",
            source_scope="remote",
            metadata=(("allow_scripts", "false"), ("library", "team")),
        )
    )

    class Ctx:
        handles = SessionHandles(skill_registry=registry)
        session_id = "s1"

    plugin = RunSkillScriptPlugin()
    result = plugin.on_execute_tool("run_skill_script", {"skill": "pdf", "script": "hello.py"}, ctx=Ctx())
    assert "refused" in result["error"]


def test_register_pulled_records_from_a_tree(tmp_path: Path) -> None:
    _skill(tmp_path, "pdf-tools")
    item = type(
        "Pulled",
        (),
        {
            "root": tmp_path / "pdf-tools",
            "name": "pdf-tools",
            "digest": "sha256:" + "ab" * 32,
            "version": "1.0.0",
            "library_id": "team",
            "allow_scripts": False,
        },
    )()
    registry = SkillRegistry()
    records = register_pulled_records(registry, [item])
    assert records[0].name == "pdf-tools"
    assert records[0].source_scope == "remote"


def test_unknown_source_is_plain_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ArtifactLibraryRegistry"):
        attach_skill_catalog_plugin(
            type("Ctx", (), {"handles": SessionHandles()})(),
            {"spec": {"skills": ["@ghost/pdf-tools"]}},
            tmp_path,
        )


def test_non_native_impl_still_registers_remote_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.skills.plugins.sk_catalog import SkillCatalogPlugin

    _skill(tmp_path, "pdf-tools")
    item = type(
        "Pulled",
        (),
        {
            "root": tmp_path / "pdf-tools",
            "name": "pdf-tools",
            "digest": "sha256:" + "ab" * 32,
            "version": "1.0.0",
            "library_id": "team",
            "allow_scripts": False,
        },
    )()
    monkeypatch.setattr(SkillCatalogPlugin, "_build_from_selected_impl", lambda self, refs, base_dir: None)
    plugin = SkillCatalogPlugin({"spec": {"skills": ["@team/pdf-tools"]}}, tmp_path, impl="other", pulled=[item])
    assert [record.name for record in plugin.registry.all()] == ["pdf-tools"]
    assert "pdf-tools" in plugin.collect_context()[0].content


def test_prompt_and_agent_skill_formats(tmp_path: Path) -> None:
    from mas.library.skills.plugins.format_agent_skill import AgentSkillFormat
    from mas.library.skills.plugins.format_prompt import PromptFormat
    from mas.runtime.catalog.errors import NotFound

    with pytest.raises(NotFound):
        PromptFormat().inspect(tmp_path)
    with pytest.raises(NotFound):
        AgentSkillFormat().inspect(tmp_path)
    (tmp_path / "PROMPT.md").write_text("---\nname: greet\ndescription: say hi\n---\nHi\n", encoding="utf-8")
    info = PromptFormat().inspect(tmp_path)
    assert (info.name, info.kind, info.description) == ("greet", "prompt", "say hi")
    (tmp_path / "PROMPT.md").write_text("no frontmatter\n", encoding="utf-8")
    assert PromptFormat().inspect(tmp_path).name == tmp_path.name

    (tmp_path / "SKILL.md").write_text("---\nname: s\n---\n", encoding="utf-8")
    with pytest.raises(NotFound, match="needs name and description"):
        AgentSkillFormat().inspect(tmp_path)
    (tmp_path / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\nmetadata:\n  version: '2.0'\n---\n", encoding="utf-8"
    )
    info = AgentSkillFormat().inspect(tmp_path)
    assert (info.name, info.versions, info.latest) == ("s", ("2.0",), "2.0")
    (tmp_path / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\n", encoding="utf-8")
    assert AgentSkillFormat().inspect(tmp_path).versions == ()


def test_manifest_refs_accept_strings_and_mappings() -> None:
    from agentskills.spec import prompt_refs_from_manifest, skill_refs_from_manifest

    manifest = {"spec": {"skills": ["a", {"ref": "@t/b"}, {"name": "c"}, "", {}], "prompts": [" p ", {"ref": "q"}]}}
    assert skill_refs_from_manifest(manifest) == ["a", "@t/b", "c"]
    assert prompt_refs_from_manifest(manifest) == ["p", "q"]
    assert prompt_refs_from_manifest(None) == []
    assert prompt_refs_from_manifest({"spec": {"prompts": "x"}}) == []


def test_coerce_skill_impl_reads_enum_values() -> None:
    from enum import Enum

    from mas.library.skills.plugins.skill_plugin_registry import coerce_skill_impl

    class Impl(Enum):
        ADK = "ADK"

    assert coerce_skill_impl(Impl.ADK) == "adk"
    assert coerce_skill_impl(None) == "native"
