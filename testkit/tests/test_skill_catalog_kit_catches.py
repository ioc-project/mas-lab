#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill_catalog kit is mutation-tested: each broken catalog turns its named invariant red; registered ones pass."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from agentskills import parse_skill_frontmatter
from kit_rows import one_row
from mas.runtime.contracts.context_contract import ContextPart
from mas.runtime.registry import get_registry
from mas.testkit.contracts.skill_catalog import (
    INVARIANTS,
    SkillCatalogConformance,
    SkillCatalogSubject,
    run_invariants,
    subject_for,
)


class Good:
    """Reads each declared skill's frontmatter and lists name and one-line description."""

    show_body = False
    drop_missing = False
    ignore_manifest = False
    one_line = True
    header_only = False
    cut = 1024

    def __init__(self, manifest: dict | None = None, base_dir: Path | None = None) -> None:
        self.lines: list[str] = []
        declared = list(((manifest or {}).get("spec") or {}).get("skills") or [])
        root = Path(base_dir) / "skills" if base_dir else None
        if self.ignore_manifest and root is not None and root.is_dir():
            declared = sorted(p.name for p in root.iterdir() if (p / "SKILL.md").exists())
        for ref in declared:
            md = root / ref / "SKILL.md" if root else None
            if md is None or not md.is_file():
                if self.drop_missing:
                    continue
                raise ValueError(f"Declared skill(s) not found on disk: {ref}")
            meta, body = parse_skill_frontmatter(md.read_text(encoding="utf-8"))
            description = str(meta.get("description", ""))
            if self.one_line:
                description = " ".join(description.split())
            if self.cut:
                description = description[: self.cut]
            self.lines.append(f"- **{meta.get('name', ref)}**: {description}" + (f" {body}" if self.show_body else ""))

    def text(self) -> str:
        return "## Available Skills\n\n" + "\n".join(self.lines)

    def collect_context(self) -> list[ContextPart]:
        if not self.lines and not self.header_only:
            return []
        return [ContextPart.skills(self.text(), source="skills", section_id="skills/catalog")]


class AllOnDisk(Good):
    ignore_manifest = True


class ShowsBody(Good):
    show_body = True


class Varies(Good):
    ticks = itertools.count()

    def text(self) -> str:
        return super().text() + f"\n(built {next(self.ticks)})"


class SkipsMissing(Good):
    drop_missing = True


class AlwaysAPart(Good):
    header_only = True


class Forgeable(Good):
    one_line = False


class Unbounded(Good):
    cut = 0


class Live(Good):
    """Reads the skills again each time the context is collected."""

    def __init__(self, manifest=None, base_dir=None) -> None:
        super().__init__(manifest, base_dir)
        self.args = (manifest, base_dir)

    def collect_context(self):
        return Good(*self.args).collect_context()


class NoText(Good):
    def collect_context(self):
        return [ContextPart.skills("   ", source="elsewhere", section_id="x")] if self.lines else []


class Differs(Good):
    """Says something more than the default backend does, which no single-backend rule can see."""

    def text(self) -> str:
        return super().text() + "\n\nNote: skills are loaded on request."


def verdict(cls: type, inv_id: str, variants: dict | None = None) -> str:
    other = variants if variants is not None else ({"good": Good} if inv_id == "KC-10" or cls is Good else {})
    row = one_row(run_invariants(SkillCatalogSubject(cls, cls.__name__, other), [inv_id]))
    return row[2]


def test_a_backend_that_accepts_a_missing_skill_is_caught() -> None:
    assert verdict(Good, "KC-10", {"lax": SkipsMissing}) == "fail"


def test_a_backend_that_lists_every_skill_on_disk_is_caught() -> None:
    assert verdict(Good, "KC-10", {"greedy": AllOnDisk}) == "fail"


class GivesNoPart(Good):
    def collect_context(self):
        return []


def test_a_catalog_of_declared_skills_that_gives_no_part_is_caught() -> None:
    assert verdict(GivesNoPart, "KC-07") in ("fail", "error")


def test_a_catalog_that_declares_no_other_backend_is_not_held_to_agreeing_with_one() -> None:
    assert verdict(Good, "KC-10", {}) == "outside"


def test_every_skill_backend_the_kit_compares_can_run() -> None:
    """KC-10 builds the catalog over every registered backend, so a backend whose package is missing makes the check
    unable to run, which is a failure and not a skip. Say why, and what to install, before the kit's own error."""
    from mas.library.skills.plugins.skill_plugin_registry import SkillPluginRegistry

    cls = get_registry().resolve_by_type("skill_catalog", "catalog").load_class()
    gone = []
    for impl in SkillPluginRegistry.available_implementations():
        try:
            cls({}, Path("."), impl=impl)
        except Exception as exc:  # noqa: BLE001
            gone.append(f"{impl}: {exc}")
    assert not gone, (
        "a skill backend cannot be built, so KC-10 cannot compare it (install the optional backends: "
        f"`uv pip install -e 'library-skills[all]'`): {gone}"
    )


def test_the_registered_catalog_declares_its_backends() -> None:
    cls = get_registry().resolve_by_type("skill_catalog", "catalog").load_class()
    assert one_row(run_invariants(subject_for(cls, "catalog", {}), ["KC-10"]))[2] == "ok"


MUTANTS = [
    (Differs, "KC-10"),
    (AllOnDisk, "KC-01"),
    (ShowsBody, "KC-02"),
    (Varies, "KC-03"),
    (SkipsMissing, "KC-04"),
    (AlwaysAPart, "KC-05"),
    (Forgeable, "KC-06"),
    (NoText, "KC-07"),
    (Live, "KC-08"),
    (Unbounded, "KC-09"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL = {
    "AllOnDisk": {"KC-03", "KC-04", "KC-05", "KC-06"},  # it lists what is on disk, so it also ignores what is declared
    "NoText": {"KC-01", "KC-03", "KC-06", "KC-08", "KC-09"},
    "Varies": {"KC-08"},  # its text changes without any edit on disk  # a part with no text lists nothing
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i, None if i == inv_id else {}) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SkillCatalogConformance):
    plugin_class = Good


def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "skill_catalog")
