#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill_impl kit is mutation-tested: a broken implementation turns its invariant red; registered ones pass."""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from kit_rows import one_row
from mas.library.skills.plugins.plugin_skills_native import NativeSkillPlugin
from mas.runtime.registry import get_registry
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.skill_impl import (
    INVARIANTS,
    SkillImplConformance,
    SkillImplSubject,
    run_invariants,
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


class NoStdinKnob(Good):
    """A plugin whose run_script takes no stdin (the abstract contract has none): the script gets an end of input."""

    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None):
        return super().run_script(skill_name, script_name, args, timeout, env_extra, "")


class NoStdinKnobFeedsText(Good):
    """The same, but the script is handed text nobody gave: it does not read an end of input."""

    def run_script(self, skill_name, script_name, args=None, timeout=30, env_extra=None):
        return super().run_script(skill_name, script_name, args, timeout, env_extra, "stray")


def verdict(cls: type, inv_id: str) -> str:
    subject = SkillImplSubject(lambda root: cls(base_dir=root), cls.__name__)
    return one_row(run_invariants(subject, [inv_id]))[2]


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
    (NoStdinKnobFeedsText, "KI-17"),
]
# a mutant that breaks one rule can also break the rule next to it
COLLATERAL: dict[str, set[str]] = {
    "DropsOne": {"KI-03", "KI-12"},
    "NoResources": set(),
    "UnknownIsEmpty": {"KI-11"},
    "Inverted": {"KI-08", "KI-09", "KI-10", "KI-11", "KI-16", "KI-17"},
    "RunsAnywhere": {"KI-15"},  # the shipped plugin keeps all the output
    "Opinionated": {"KI-14"},
    "SharedDir": {"KI-09"},
    "Mutates": set(),
}


def test_good_is_correct() -> None:
    assert {i: verdict(Good, i) for i in INVARIANTS} == dict.fromkeys(INVARIANTS, "ok")


@pytest.mark.parametrize(("cls", "inv_id"), MUTANTS, ids=[f"{c.__name__}-{i}" for c, i in MUTANTS])
def test_mutant_turns_only_its_invariant_red(cls: type, inv_id: str) -> None:
    red = {i for i in INVARIANTS if verdict(cls, i) in ("fail", "error")}
    assert inv_id in red
    assert red <= {inv_id} | COLLATERAL.get(cls.__name__, set()), f"{cls.__name__} also turns {sorted(red)} red"


def test_every_invariant_has_a_mutant() -> None:
    assert {i for _, i in MUTANTS} == set(INVARIANTS)


def test_a_plugin_that_declares_no_stdin_is_not_held_to_the_text_but_still_to_the_end_of_input() -> None:
    assert verdict(NoStdinKnob, "KI-16") == "outside"  # not in its contract: no row
    assert verdict(NoStdinKnob, "KI-17") == "ok"
    assert verdict(NoStdinKnobFeedsText, "KI-17") in ("fail", "error")


class TestGoodConformance(SkillImplConformance):
    plugin_class = Good


# Findings: native joins a script name to the skill folder without a check, so ../ or an absolute path runs a file
# outside the skill; adk and langchain follow a link inside references/ to a file outside the skill; langchain
# names an empty resource in an activation.
def _registered() -> list[str]:
    return sorted(e["urn"].rsplit(".", 1)[-1] for e in get_registry().list() if e["category"] == "skill_impl")
