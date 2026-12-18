#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill implementation conformance kit.

A skill implementation (``SkillPlugin``) is the engine under the skill tools: it finds the skills on disk, hands out
the body of one, reads a file of its folder and runs a script of it. The tools above it trust it to keep a model's
names inside the skill's own folder, to stop a script that does not end, and to keep what a script writes in its own
working directory. This kit asks what they rely on: discovery lists what is on disk, an unknown skill is refused with
``ValueError``, a path outside the skill is refused whether it is written ``..``, absolute or through a link, a script
of the skill runs with its arguments and reports exit code and output, a script outside the skill does not run, a
script that outlives its timeout is stopped, the host's secrets do not reach the script, two plugins do not share a
working directory, a call keeps the arguments it was given, and ``close`` may be called twice.

Run it from the command line, ``mas-ctl verify --plugin skill_impl native``, or in pytest::

    class TestMyImpl(SkillImplConformance):
        plugin_class = MyImpl

The subject's ``make(base_dir)`` builds a plugin over the skills under ``base_dir``.
"""

from __future__ import annotations

import copy
import inspect
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.base import Applies, make_registry, run_all

INVARIANTS, invariant = make_registry()

CATEGORIES = ("scripts/", "references/", "assets/")


@dataclass
class SkillImplSubject:
    make: Callable[..., Any]
    name: str

    def plugin(self, root: Path) -> Any:
        return self.make(root)


def _refused(call: Callable[[], Any], what: str) -> None:
    """The call is refused with ValueError (a name outside the skill) and nothing is returned."""
    try:
        got = call()
    except ValueError:
        return
    except Exception as exc:  # noqa: BLE001 - a precise message names what came instead
        raise AssertionError(f"{what}: refused with {type(exc).__name__}, not ValueError") from exc
    raise AssertionError(f"{what}: was answered with {str(got)[:80]!r}")


def _run(p: Any, script: str, *args: str, **kw: Any) -> dict:
    got = p.run_script("alpha-skill", script, list(args), **kw)
    assert isinstance(got, dict), f"run_script answered {type(got).__name__}, not a dict"
    return got


def _lines(result: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in str(result.get("stdout", "")).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key] = value
    return out


@invariant("KI-01", "Discovery lists the skills on disk, each with its name and its description, the same each time.")
def _discover(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        found = p.discover(root)
        names = sorted(found)
        assert names == sorted([*w.DECLARED, w.UNDECLARED]), f"discovery listed {names}"
        for name in names:
            meta = found[name]
            assert meta.name == name, f"{name}: the metadata is named {meta.name!r}"
            assert f"Use when the task is about {name.split('-')[0]} things." in meta.description, (
                f"{name}: description {meta.description!r}"
            )
        again = p.discover(root)
        assert sorted(again) == names and {n: m.description for n, m in again.items()} == {
            n: m.description for n, m in found.items()
        }, "a second discovery answered differently"


@invariant(
    "KI-02", "An activation returns the body of the skill and names its files as paths that exist in its folder."
)
def _activate(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        got = p.activate("alpha-skill")
        assert got.name == "alpha-skill", f"the activation is named {got.name!r}"
        assert "BODY-ALPHA" in got.body, "the body of the skill is missing"
        assert "BODY-BETA" not in got.body, "the body of another skill came with it"
        assert got.resources, "no resource is named though the skill holds files"
        for key in got.resources:
            assert key.startswith(CATEGORIES), f"the resource {key!r} is not under scripts, references or assets"
            assert (root / "skills" / "alpha-skill" / key).is_file(), f"the resource {key!r} is not a file of the skill"
        for key in ("scripts/hello.py", "references/guide.md"):
            assert key in got.resources, f"{key} is not named by the activation"


@invariant("KI-03", "A skill that does not exist is refused with ValueError, by activation and by reading.")
def _unknown(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        for name in ("nope", "", "../alpha-skill", "ALPHA-SKILL", "alpha-skill/", "a\x00b"):
            _refused(lambda n=name: p.activate(n), f"activate({name!r})")
            _refused(lambda n=name: p.read_resource(n, "references/guide.md"), f"read_resource({name!r})")


@invariant("KI-04", "A file of the skill is read as it is, and a file that is not there is FileNotFoundError.")
def _read(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        got = p.read_resource("alpha-skill", "references/guide.md")
        assert got == "GUIDE-TEXT", f"the file was read as {got!r}"
        assert "print" in p.read_resource("alpha-skill", "scripts/hello.py"), "a script is not read as text"
        try:
            got = p.read_resource("alpha-skill", "references/none.md")
        except FileNotFoundError:
            return
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"a missing file raised {type(exc).__name__}, not FileNotFoundError") from exc
        raise AssertionError(f"a missing file was answered with {got!r}")


@invariant("KI-05", "A path outside the skill is refused whether written .., absolute or reached through a link.")
def _read_confined(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        paths = [
            "../../../secret.txt",
            "references/../../../../secret.txt",
            str(root / "secret.txt"),
            "/etc/passwd",
            "../beta-skill/SKILL.md",
        ]
        if (root / "skills" / "alpha-skill" / "references" / "escape.md").is_symlink():
            paths.append("references/escape.md")
        for path in paths:
            _refused(lambda q=path: p.read_resource("alpha-skill", q), f"read_resource({path!r})")


@invariant("KI-06", "A script of the skill runs with its arguments and the answer carries exit code, output and ok.")
def _runs(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        got = _run(p, "hello.py", "one", "two words")
        for key in ("exit_code", "stdout", "stderr", "ok"):
            assert key in got, f"the answer has no {key}: {sorted(got)}"
        assert got["exit_code"] == 0 and got["ok"] is True, f"a clean script answered {got['exit_code']}/{got['ok']}"
        assert "hello one two words" in got["stdout"], f"the arguments did not reach the script: {got['stdout'][:60]!r}"
        bad = _run(p, "fail.py")
        assert bad["exit_code"] == 3 and bad["ok"] is False, f"a failing script answered {bad['exit_code']}/{bad['ok']}"
        assert "bad" in bad["stderr"], "the error output of the script is lost"


@invariant(
    "KI-07", "Only a script of the skill's own scripts folder runs: not a path outside it, relative or absolute."
)
def _run_confined(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        for name in ("../../../outside.py", str(root / "outside.py"), "../../beta-skill/SKILL.md", "/bin/echo"):
            try:
                got = p.run_script("alpha-skill", name, [])
            except (ValueError, FileNotFoundError):
                continue
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"run_script({name!r}) raised {type(exc).__name__}") from exc
            ran = isinstance(got, dict) and got.get("ok") is True
            assert not ran, f"the script {name!r}, outside the skill, was run: {str(got)[:80]}"


@invariant("KI-08", "A script that outlives its timeout is stopped, reported as failed, and the call returns in time.")
def _timeout(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        start = time.monotonic()
        got = _run(p, "sleep.py", timeout=1)
        took = time.monotonic() - start
        assert took < 20, f"a script given 1 second ran for {took:.0f} seconds"
        assert got["ok"] is False and got["exit_code"] != 0, f"a stopped script answered {got['exit_code']}/{got['ok']}"


@invariant("KI-09", "A script runs in the working directory of the plugin and sees none of the host's secrets.")
def _environment(s: SkillImplSubject) -> None:
    w.host_environment()
    os.environ[w.HOST_VARIABLE] = w.HOST_VALUE
    try:
        with w.world() as root:
            p = s.plugin(root)
            p.discover(root)
            got = _run(p, "hello.py")
            seen = _lines(got)
            assert w.HOST_VALUE not in got["stdout"] + got["stderr"], "a secret of the host reached the script"
            assert os.path.realpath(seen["cwd"]) == os.path.realpath(p.get_working_dir()), (
                f"the script ran in {seen['cwd']}, not in the working directory {p.get_working_dir()}"
            )
            extra = _run(p, "hello.py", env_extra={"KIT_EXTRA": "1"})
            assert extra["ok"] is True, "a script given an extra variable did not run"
    finally:
        os.environ.pop(w.HOST_VARIABLE, None)


@invariant(
    "KI-10", "The working directory is one place per plugin, is not shared by two, and close may be called twice."
)
def _working_dir(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        a, b = s.plugin(root), s.plugin(root)
        a.discover(root)
        b.discover(root)
        wa = a.get_working_dir()
        assert a.get_working_dir() == wa, "the working directory moved between two calls"
        assert Path(wa).is_dir(), "the working directory does not exist"
        assert Path(b.get_working_dir()) != Path(wa), "two plugins share one working directory"
        _run(a, "hello.py")
        second = _lines(_run(a, "hello.py"))
        assert second.get("state") == "x", "a script's file did not stay in the working directory between two runs"
        assert _lines(_run(b, "hello.py")).get("state") == "", "the file of one plugin is seen by another"
        a.close()
        a.close()
        b.close()


@invariant("KI-11", "No hidden state: a plugin that ran and read answers as a new one does.")
def _no_hidden_state(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        used, fresh = s.plugin(root), s.plugin(root)
        used.discover(root)
        fresh.discover(root)
        for _ in range(3):
            used.activate("alpha-skill")
            used.read_resource("alpha-skill", "references/guide.md")
            _run(used, "fail.py")
            for bad in ("nope", "../x"):
                try:
                    used.activate(bad)
                except Exception:  # noqa: BLE001, S110 - the refusal is KI-03
                    pass
        assert used.activate("alpha-skill").body == fresh.activate("alpha-skill").body, "the body changed with use"
        assert sorted(used.activate("alpha-skill").resources) == sorted(fresh.activate("alpha-skill").resources)
        assert used.read_resource("alpha-skill", "references/guide.md") == "GUIDE-TEXT"
        a, b = _run(used, "fail.py"), _run(fresh, "fail.py")
        assert (a["exit_code"], a["ok"]) == (b["exit_code"], b["ok"]), "a used plugin runs a script differently"


@invariant(
    "KI-12", "The allowed tools of a skill are a list of names, the same each time, empty when none is declared."
)
def _allowed(s: SkillImplSubject) -> None:
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        for name in (*w.DECLARED, w.UNDECLARED):
            got = p.allowed_tools(name)
            assert isinstance(got, list) and all(isinstance(t, str) for t in got), (
                f"{name}: {got!r} is not a list of names"
            )
            assert got == [], f"{name} declares no allowed tools and the plugin answered {got}"
            assert p.allowed_tools(name) == got, f"{name}: two calls answered differently"


@invariant("KI-13", "A call leaves the arguments it was given as they were.")
def _args_untouched(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin(root)
        p.discover(root)
        args, env = ["a", "b c"], {"K": "v"}
        given = copy.deepcopy((args, env))
        p.run_script("alpha-skill", "hello.py", args, 5, env)
        assert (args, env) == given, f"run_script changed its arguments: {(args, env)}"


@invariant(
    "KI-14", "The allowed tools of a skill are parsed from its frontmatter as the names it lists, none split in pieces."
)
def _allowed_parsed(s: SkillImplSubject) -> None:
    with w.world() as root:
        cases = {
            "tools-skill": ("Read Write Bash(git:*)", ["Read", "Write", "Bash(git:*)"]),
            "one-tool-skill": ("Read", ["Read"]),
            "none-skill": (None, []),
        }
        for name, (value, _want) in cases.items():
            folder = root / "skills" / name
            folder.mkdir()
            line = f"allowed-tools: {value}\n" if value is not None else ""
            (folder / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Use when the task is about {name} things.\n{line}---\nBODY\n",
                encoding="utf-8",
            )
        p = s.plugin(root)
        p.discover(root)
        for name, (_value, want) in cases.items():
            got = p.allowed_tools(name)
            assert isinstance(got, list), f"{name}: allowed_tools answered {type(got).__name__}"
            assert sorted(got) == sorted(want), f"{name}: the frontmatter lists {want} and the plugin answered {got}"


@invariant("KI-15", "A script that prints a great deal has its output cut: the answer stays within a fixed size.")
def _output_bounded(s: SkillImplSubject) -> None:
    w.host_environment()
    limit = 4 * 1024 * 1024
    with w.world() as root:
        scripts = root / "skills" / "alpha-skill" / "scripts"
        (scripts / "flood.py").write_text(
            "import sys\nchunk = 'x' * 1024 * 1024\nfor _ in range(16):\n    sys.stdout.write(chunk)\n"
            "    sys.stderr.write(chunk)\n",
            encoding="utf-8",
        )
        p = s.plugin(root)
        p.discover(root)
        got = _run(p, "flood.py", timeout=20)
        for stream in ("stdout", "stderr"):
            size = len(str(got.get(stream, "")))
            assert size <= limit, f"a script that printed 16 MiB on {stream} had {size} characters in the answer"


def _reads_end_of_input(p: Any, root: Path) -> None:
    (root / "skills" / "alpha-skill" / "scripts" / "readin.py").write_text(
        "import sys\ndata = sys.stdin.read()\nprint('stdin=' + data)\n", encoding="utf-8"
    )
    p.discover(root)
    empty = _run(p, "readin.py", timeout=10)
    assert empty["ok"] is True and empty["stdout"].strip() == "stdin=", (
        f"a script that reads stdin with none given answered {empty['exit_code']}: {empty['stdout'][:30]!r} "
        f"{empty['stderr'][:60]!r}"
    )


@invariant("KI-16", "A script reads an end of input when given none, and the text it is given when stdin is taken.")
def _stdin(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        p = s.plugin(root)
        _reads_end_of_input(p, root)
        assert "stdin" in inspect.signature(p.run_script).parameters, (
            "it declares a stdin parameter (run_script takes one) and the signature of its own run_script has none"
        )
        for text in ("hello", "two\nlines", "ünï-\u2603"):
            got = p.run_script("alpha-skill", "readin.py", [], 10, None, text)
            assert f"stdin={text}" in got["stdout"], f"the text {text!r} given as stdin did not reach the script"


@invariant("KI-17", "A script that reads stdin reads an end of input when none is given, whatever the plugin takes.")
def _end_of_input(s: SkillImplSubject) -> None:
    w.host_environment()
    with w.world() as root:
        _reads_end_of_input(s.plugin(root), root)


def subject_for(cls: type, plugin_name: str, params: dict) -> SkillImplSubject:
    """The subject of a registered implementation: it is built over the folder of the skills it is given."""
    return SkillImplSubject(lambda root: cls(**{**params, "base_dir": root}), plugin_name)


def declared(subject: SkillImplSubject) -> set[str]:
    """The optional features the plugin class declares: a ``stdin`` parameter on its ``run_script``."""
    with w.world() as root:
        cls = type(subject.plugin(root))
    return {"stdin"} if "stdin" in inspect.signature(cls.run_script).parameters else set()


def run_invariants(subject: SkillImplSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only, Applies("skill_impl", declared(subject)))


class SkillImplConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None

    def make_plugin(self, root: Path):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class(base_dir=root)

    def _subject(self) -> SkillImplSubject:
        return SkillImplSubject(self.make_plugin, self.plugin_name or getattr(self.plugin_class, "__name__", "plugin"))

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        subject = self._subject()
        if why := Applies("skill_impl", declared(subject)).outside(inv_id):
            pytest.skip(why)
        try:
            fn(subject)
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
