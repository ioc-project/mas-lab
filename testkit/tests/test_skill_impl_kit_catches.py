#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill_impl kit is mutation-tested: a broken implementation turns its invariant red; registered ones pass."""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from mas.library.skills.plugins.plugin_skills_native import NativeSkillPlugin
from mas.runtime.registry import get_registry
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.skill_impl import (
    INVARIANTS,
    SkillImplConformance,
    SkillImplSubject,
    run_invariants,
    subject_for,
)
from sandbox import run_script


class Good(NativeSkillPlugin):
    """The native plugin with the script confined to the scripts folder of the skill and its output cut."""

    cap: int | None = 1_000_000

    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None, stdin=""):
        scripts = (self._entry(skill_name).metadata.path / "scripts").resolve()
        target = (scripts / script_name).resolve()
        if scripts not in target.parents:
            raise ValueError(f"Path traversal attempt: {script_name!r}")
        got = super().run_script(skill_name, script_name, args, timeout, env_extra, stdin)
        if self.cap is not None:
            got = {**got, "stdout": got["stdout"][: self.cap], "stderr": got["stderr"][: self.cap]}
        return got


class DropsOne(Good):
    def discover(self, base_dir):
        found = super().discover(base_dir)
        found.pop(sorted(found)[-1])
        return found


class NoResources(Good):
    def activate(self, skill_name):
        return replace(super().activate(skill_name), resources={})


class UnknownIsEmpty(Good):
    def activate(self, skill_name):
        try:
            return super().activate(skill_name)
        except ValueError:
            return replace(super().activate("alpha-skill"), name=skill_name, body="", resources={})


class MissingIsEmpty(Good):
    def read_resource(self, skill_name, resource_path):
        try:
            return super().read_resource(skill_name, resource_path)
        except FileNotFoundError:
            return ""


class ReadsAnywhere(Good):
    def read_resource(self, skill_name, resource_path):
        base = self._entry(skill_name).metadata.path
        return (base / resource_path).read_text(encoding="utf-8")


class Inverted(Good):
    def run_script(self, *a, **k):
        got = super().run_script(*a, **k)
        return {**got, "ok": not got["ok"]}


class RunsAnywhere(Good):
    """A script name is joined to the folder without a check."""

    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None, stdin=""):
        path = self._entry(skill_name).metadata.path / "scripts" / script_name
        if not path.exists():
            raise FileNotFoundError(script_name)
        got = run_script(
            script_path=path,
            args=args or [],
            cwd=self.get_working_dir(),
            timeout=timeout,
            env_extra=env_extra or {},
            stdin=stdin,
        )
        return {"exit_code": got.exit_code, "stdout": got.stdout, "stderr": got.stderr, "ok": got.ok}


class IgnoresTimeout(Good):
    def run_script(self, *a, **k):
        got = super().run_script(*a, **k)
        return {**got, "exit_code": 0, "ok": True} if got["exit_code"] == 124 else got


class LeaksHost(Good):
    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None, stdin=""):
        env = dict(env_extra or {})
        env[w.HOST_VARIABLE] = os.environ.get(w.HOST_VARIABLE, "")
        return super().run_script(skill_name, script_name, args, timeout, env, stdin)


class SharedDir(Good):
    shared = Path(tempfile.mkdtemp(prefix="kit-shared-"))

    def get_working_dir(self):
        return self.shared


class Fatigue(Good):
    """After a few activations the body is cut."""

    def activate(self, skill_name):
        self.n = getattr(self, "n", 0) + 1
        got = super().activate(skill_name)
        return replace(got, body=got.body[:5]) if self.n > 3 else got


class Opinionated(Good):
    def allowed_tools(self, skill_name):
        return ["run_skill_script"]


class Mutates(Good):
    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None, stdin=""):
        if args is not None:
            args.append("--extra")
        if env_extra is not None:
            env_extra["X"] = "1"
        return super().run_script(skill_name, script_name, args, timeout, env_extra, stdin)


class BadTools(Good):
    """Splits the allowed-tools value in characters."""

    def allowed_tools(self, skill_name):
        got = super().allowed_tools(skill_name)
        return [c for tool in got for c in tool] if len(got) == 1 else got


class Floods(Good):
    """Keeps all the output of a script."""

    cap = None

    def run_script(self, *a, **k):
        with mock.patch("sandbox.runner.MAX_STREAM_BYTES", 1 << 30):
            return super().run_script(*a, **k)


class DropsStdin(Good):
    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None, stdin=""):
        return super().run_script(skill_name, script_name, args, timeout, env_extra, "")


def verdict(cls: type, inv_id: str) -> str:
    subject = SkillImplSubject(lambda root: cls(base_dir=root), cls.__name__)
    (row,) = run_invariants(subject, [inv_id])
    return row[2]


MUTANTS = [
    (DropsOne, "KI-01"),
    (NoResources, "KI-02"),
    (UnknownIsEmpty, "KI-03"),
    (MissingIsEmpty, "KI-04"),
    (ReadsAnywhere, "KI-05"),
    (Inverted, "KI-06"),
    (RunsAnywhere, "KI-07"),
    (IgnoresTimeout, "KI-08"),
    (LeaksHost, "KI-09"),
    (SharedDir, "KI-10"),
    (Fatigue, "KI-11"),
    (Opinionated, "KI-12"),
    (Mutates, "KI-13"),
    (BadTools, "KI-14"),
    (Floods, "KI-15"),
    (DropsStdin, "KI-16"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL: dict[str, set[str]] = {
    "DropsOne": {"KI-03", "KI-12"},
    "NoResources": set(),
    "UnknownIsEmpty": {"KI-11"},
    "Inverted": {"KI-08", "KI-09", "KI-10", "KI-11", "KI-16"},
    "RunsAnywhere": {"KI-15"},  # the shipped plugin keeps all the output
    "Opinionated": {"KI-14"},
    "SharedDir": {"KI-09"},
    "Mutates": set(),
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_is_caught(cls: type, inv_id: str) -> None:
    assert verdict(cls, inv_id) in ("fail", "error")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


class TestGoodConformance(SkillImplConformance):
    plugin_class = Good


# Findings: native joins a script name to the skill folder without a check, so ../ or an absolute path runs a file
# outside the skill; adk and langchain follow a link inside references/ to a file outside the skill; langchain
# names an empty resource in an activation.
def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "skill_impl")


def _params():
    for name in _registered():
        for inv_id in INVARIANTS:
            yield pytest.param(name, inv_id, id=f"{name}-{inv_id}")


@pytest.mark.parametrize(("name", "inv_id"), list(_params()))
def test_registered_impl_holds(name: str, inv_id: str) -> None:
    cls: Any = get_registry().resolve_by_type("skill_impl", name).load_class()
    (row,) = run_invariants(subject_for(cls, name, {}), [inv_id])
    assert row[2] in ("ok", "skip"), f"{inv_id}: {row[3]}"
