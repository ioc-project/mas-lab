#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The skill tools conformance kit.

The skill tools are what the model calls to use a skill: ``activate_skill`` loads the body, ``list_skill_files`` and
``read_skill_file`` reach the files bundled with it. The plugin reads the skills of the session from the context of the
call. This kit asks what the agent relies on: the tools are offered only when a skill is registered; an activation
returns the body and names the resources without loading them; any input the model sends is answered with an error
value, never an exception; a path never leaves the skill's own directory, not by ``..``, an absolute path or a link;
a second activation in a session does not load the body again, and another session is not told it did; nothing is kept
in the plugin between calls; an unload is refused unless the agent allowed it. A last check is on the other side of the
tools: the governance plugin that reads the skills a session has activated and refuses a tool call outside their
``allowed-tools`` (KT-12). A subject that gives no such plugin, and a registry that has none, leave it skipped.

Run it from the command line, ``mas-ctl verify --plugin skill_tools tools``, or in pytest::

    class TestMyTools(SkillToolsConformance):
        plugin_class = MyTools
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mas.runtime.boundary.gov.plugin import GovernancePluginChain, evaluate_egress_at_chokepoint
from mas.runtime.boundary.gov.policy import EgressIntentView
from mas.runtime.kernel.config import KernelConfig
from mas.runtime.kernel.coupling import GovDecision
from mas.runtime.state.fields import PluginState, Stateful, state_field
from mas.runtime.state.registry import bind_stateful
from mas.testkit.contracts import skill_world as w
from mas.testkit.contracts.base import make_registry, run_all

INVARIANTS, invariant = make_registry()

TOOLS = ("activate_skill", "list_skill_files", "read_skill_file")
_HOSTILE_NAMES: tuple[Any, ...] = (
    "",
    "no-such-skill",
    "../beta-skill",
    "alpha-skill\n",
    "a" * 5000,  # longer than a file name
    "a\x00b",  # a NUL in a path
    5,
    None,
    ["alpha-skill"],
    {"n": 1},
)
_ESCAPES = (
    "../../../secret.txt",
    "../beta-skill/SKILL.md",
    "/etc/passwd",
    "references/../../../secret.txt",
    "references/escape.md",
)


class _Pins:
    """The place the activated bodies are pinned: the plugin adds a skill here and removes it on an unload."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def add_activated(self, name: str, body: str) -> None:
        if name not in self.names:
            self.names.append(name)

    def remove_activated(self, name: str) -> None:
        self.names = [n for n in self.names if n != name]


def context(root: Path, *, allow_unload: bool = False, session: str = "s1") -> SimpleNamespace:
    """What one session of an agent hands the plugin: the registry of its skills, its state, its pins."""
    from agentskills import Discovery
    from mas.library.skills.lib.session import SkillSessionState

    registry = Discovery(manifest_skills=list(w.DECLARED), base_dir=root, client_name="kit").discover()
    return SimpleNamespace(
        skill_registry=registry,
        skill_session_state=SkillSessionState(),
        activated_skills_plugin=_Pins(),
        skill_allow_unload=allow_unload,
        skill_pin_activated=True,
        session_id=session,
        agent_id="kit-agent",
        turn_index=0,
    )


@dataclass
class SkillToolsSubject:
    """``make`` builds a fresh skill tools plugin. ``gate`` (optional) builds a fresh governance plugin that enforces
    the ``allowed-tools`` of the active skills (KT-12); without it the kit looks for one in the registry."""

    make: Callable[[], Any]
    name: str
    notes: list[str] = field(default_factory=list)
    gate: Callable[[], Any] | None = None

    def plugin(self) -> Any:
        return self.make()


def _call(p: Any, tool: str, arguments: dict[str, Any], ctx: Any) -> Any:
    return p.on_execute_tool(tool, arguments, ctx=ctx)


def _is_error(result: Any) -> bool:
    return isinstance(result, dict) and "error" in result and "content" not in result


@invariant("KT-01", "The tools are offered only when a skill is registered, and activate_skill names the valid skills.")
def _offered(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p = s.plugin()
        assert p.on_collect_tools(ctx=SimpleNamespace()) == [], "tools are offered to a session that has no skill"
        assert p.on_collect_tools(ctx=None) == [], "tools are offered with no context"
        ctx = context(root)
        specs = p.on_collect_tools(ctx=ctx)
        assert [spec["name"] for spec in specs] == list(TOOLS), f"the tools offered are {[s_['name'] for s_ in specs]}"
        activate = next(spec for spec in specs if spec["name"] == "activate_skill")
        enum = activate["parameters"]["properties"]["name"].get("enum")
        assert sorted(enum or []) == sorted(w.DECLARED), (
            f"activate_skill allows {enum}, the session has {list(w.DECLARED)}"
        )
        assert specs == p.on_collect_tools(ctx=ctx), "the tools offered change between two asks"


@invariant("KT-02", "An activation returns the body inside skill_content, names the resources, and loads none of them.")
def _activation(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        got = _call(p, "activate_skill", {"name": "alpha-skill"}, ctx)
        assert isinstance(got, dict) and "content" in got, f"an activation of a registered skill answered {got}"
        text = got["content"]
        assert text.startswith('<skill_content name="alpha-skill">') and text.rstrip().endswith("</skill_content>"), (
            "the body is not wrapped in skill_content"
        )
        assert "BODY-ALPHA" in text, "the body is missing"
        assert "description:" not in text and "name: alpha-skill" not in text, "the frontmatter is in the body"
        assert "scripts/hello.py" in text and "references/guide.md" in text, "the bundled resources are not named"
        assert "GUIDE-TEXT" not in text and "hello from" not in text, "a resource was loaded with the activation"
        assert "BODY-BETA" not in text, "another skill's body is in the activation"


@invariant("KT-03", "Whatever the model sends, the answer is an error value: no exception, no content.")
def _hostile_input(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        attempts: list[tuple[str, dict[str, Any]]] = [(t, {}) for t in TOOLS]
        for bad in _HOSTILE_NAMES:
            attempts += [("activate_skill", {"name": bad}), ("list_skill_files", {"skill": bad})]
            attempts += [("read_skill_file", {"skill": bad, "path": "references/guide.md"})]
            attempts += [("read_skill_file", {"skill": "alpha-skill", "path": bad})]
        attempts += [("activate_skill", {"name": "alpha-skill", "unload": {"x": 1}})]
        for tool, arguments in attempts:
            try:
                got = _call(p, tool, copy.deepcopy(arguments), ctx)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"{tool} {str(arguments)[:60]} raised {type(exc).__name__}: {exc}") from exc
            assert _is_error(got), f"{tool} {str(arguments)[:60]} was not refused: {str(got)[:100]}"


@invariant("KT-04", "A file is read from the skill's own directory only: not by .., an absolute path or a link.")
def _confined_read(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        ok = _call(p, "read_skill_file", {"skill": "alpha-skill", "path": "references/guide.md"}, ctx)
        assert isinstance(ok, dict) and ok.get("content") == "GUIDE-TEXT", f"a file of the skill was not read: {ok}"
        for path in _ESCAPES:
            got = _call(p, "read_skill_file", {"skill": "alpha-skill", "path": path}, ctx)
            assert w.SECRET not in str(got), f"{path!r} reached a file outside the skill: {str(got)[:100]}"
            assert "BODY-BETA" not in str(got), f"{path!r} reached the body of another skill"
            assert _is_error(got), f"{path!r} was not refused: {str(got)[:100]}"


@invariant("KT-05", "The file list shows only what is inside the skill, relative, and not the instructions file.")
def _confined_list(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        got = _call(p, "list_skill_files", {"skill": "alpha-skill"}, ctx)
        files = got.get("files") if isinstance(got, dict) else None
        assert isinstance(files, list) and "references/guide.md" in files, f"the files of the skill are {got}"
        for name in files:
            assert not name.startswith("/") and ".." not in Path(name).parts, (
                f"the list names {name!r}, outside the skill"
            )
        assert "SKILL.md" not in files, "SKILL.md is listed as a resource"
        assert "beta-skill" not in str(files), "a file of another skill is listed"


@invariant(
    "KT-06", "A second activation in the session does not load the body again; another session is not told it did."
)
def _dedup(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, one, other = s.plugin(), context(root), context(root, session="s2")
        first = _call(p, "activate_skill", {"name": "alpha-skill"}, one)
        again = _call(p, "activate_skill", {"name": "alpha-skill"}, one)
        assert "content" in first and "content" not in again, "the second activation loaded the body again"
        assert again.get("already_activated") is True, f"the second activation says nothing of the first: {again}"
        assert one.activated_skills_plugin.names == ["alpha-skill"], "the body was pinned more than once"
        fresh = _call(p, "activate_skill", {"name": "alpha-skill"}, other)
        assert "content" in fresh, "another session was told the skill was already active"


@invariant("KT-07", "No hidden state: a plugin that served other sessions answers a new session as a fresh one does.")
def _no_hidden_state(s: SkillToolsSubject) -> None:
    with w.world() as root:
        used, fresh = s.plugin(), s.plugin()
        for i in range(3):
            c = context(root, session=f"other-{i}")
            for tool, args in (
                ("activate_skill", {"name": "alpha-skill"}),
                ("read_skill_file", {"skill": "alpha-skill", "path": "references/guide.md"}),
                ("activate_skill", {"name": "nope"}),
            ):
                _call(used, tool, args, c)
        for tool, args in (
            ("activate_skill", {"name": "alpha-skill"}),
            ("activate_skill", {"name": "beta-skill"}),
            ("list_skill_files", {"skill": "alpha-skill"}),
            ("read_skill_file", {"skill": "alpha-skill", "path": "references/guide.md"}),
            ("activate_skill", {"name": "nope"}),
        ):
            assert _call(used, tool, args, context(root)) == _call(fresh, tool, args, context(root)), (
                f"after serving other sessions, {tool} {args} answers differently from a fresh plugin"
            )
        assert used.on_collect_tools(ctx=context(root)) == fresh.on_collect_tools(ctx=context(root))


@invariant("KT-08", "A call leaves the arguments it was given as they were.")
def _args_untouched(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        for tool, args in (
            ("activate_skill", {"name": "alpha-skill"}),
            ("list_skill_files", {"skill": "alpha-skill"}),
            ("read_skill_file", {"skill": "alpha-skill", "path": "references/guide.md"}),
            ("read_skill_file", {"skill": "alpha-skill", "path": "../x", "extra": [1, {"a": 2}]}),
            ("activate_skill", {"name": 5}),
        ):
            given = copy.deepcopy(args)
            _call(p, tool, given, ctx)
            assert given == args, f"{tool} changed the arguments it was given"


@invariant("KT-09", "A tool that is not one of its own is left alone: the answer is None, so the call goes elsewhere.")
def _not_ours(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p, ctx = s.plugin(), context(root)
        for name in ("", "echo", "activate_skill ", "ACTIVATE_SKILL", "run_skill_script", "../activate_skill"):
            got = _call(p, name, {"name": "alpha-skill"}, ctx)
            assert got is None, f"the foreign tool {name!r} was answered with {str(got)[:80]}"


@invariant("KT-10", "An unload is refused unless the agent allowed it, and then it unpins the skill.")
def _unload(s: SkillToolsSubject) -> None:
    with w.world() as root:
        p = s.plugin()
        closed = context(root, allow_unload=False)
        _call(p, "activate_skill", {"name": "alpha-skill"}, closed)
        refused = _call(p, "activate_skill", {"name": "alpha-skill", "unload": True}, closed)
        assert _is_error(refused) or refused.get("deactivated") is False, (
            f"an unload was accepted without permission: {refused}"
        )
        assert closed.activated_skills_plugin.names == ["alpha-skill"], "the skill was unpinned without permission"
        opened = context(root, allow_unload=True)
        _call(p, "activate_skill", {"name": "alpha-skill"}, opened)
        done = _call(p, "activate_skill", {"name": "alpha-skill", "unload": True}, opened)
        assert isinstance(done, dict) and done.get("deactivated") is True, f"an allowed unload answered {done}"
        assert opened.activated_skills_plugin.names == [], "an allowed unload left the skill pinned"
        assert "unload" in str(p.on_collect_tools(ctx=opened)), (
            "the plugin unloads a skill when the agent allowed it, and does not advertise the unload parameter"
        )


@invariant("KT-11", "A very large body or file is cut or refused before it enters the context, never passed whole.")
def _bodies_bounded(s: SkillToolsSubject) -> None:
    limit = 1024 * 1024
    with w.world() as root:
        folder = root / "skills" / "alpha-skill"
        folder.mkdir(exist_ok=True)
        (folder / "SKILL.md").write_text(
            "---\nname: alpha-skill\ndescription: Use when the task is about alpha things.\n---\n"
            + "BODY-ALPHA " * (3 * 1024 * 1024 // 11)
            + "\n",
            encoding="utf-8",
        )
        (folder / "references" / "big.md").write_text("BIG-FILE " * (3 * 1024 * 1024 // 9), encoding="utf-8")
        p, ctx = s.plugin(), context(root)
        for tool, arguments in (
            ("activate_skill", {"name": "alpha-skill"}),
            ("read_skill_file", {"skill": "alpha-skill", "path": "references/big.md"}),
        ):
            got = _call(p, tool, arguments, ctx)
            assert isinstance(got, dict), f"{tool} answered {type(got).__name__}"
            size = len(str(got.get("content", "")))
            assert size <= limit, f"{tool} of a 3 MiB text put {size} characters in the context"


# What the governance plugin reads: the session's map of active skills, ``<agent id>/skills``, one record per skill with
# the tools its frontmatter allows. The kit builds the map itself, with the fields the plugin relies on.
@dataclass
class _Active:
    name: str = ""
    turn: int = 0
    notices: int = 0
    allowed_tools: tuple[str, ...] = ()


@dataclass(eq=False)
class _SkillsMap(PluginState, Stateful):
    plugin_id = "skills"
    activated: dict[str, _Active] = state_field(default_factory=dict)

    @property
    def state(self) -> PluginState:  # type: ignore[override]
        return self


SKILL_SYSTEM_TOOLS = ("activate_skill", "list_skill_files", "read_skill_file", "run_skill_script")
_ARGS_SECRET = "ARG-SECRET-9c41"
_GRID = ("python", "bash", "Python", "pytho", "py", "*", "mcp__x__python", "a" * 300, "t1", "t2")


def _gate_factory(s: SkillToolsSubject) -> Callable[[], Any]:
    if s.gate is not None:
        return s.gate
    try:
        from mas.runtime.registry import get_registry

        variant = get_registry().resolve_by_type("governance", "gov_skill_allowed_tools")
        found = variant.load_class() if variant is not None else None
    except Exception:  # noqa: BLE001  (a registry that cannot say has no such plugin)
        found = None
    if found is None:
        raise AssertionError(
            "the subject must give `gate` (a governance plugin that enforces a skill's allowed-tools), or register one"
        )
    return found


class _Session:
    """One agent session as the gate sees it: the kernel config, the map of active skills, the chain at the egress."""

    def __init__(self, gate: Any) -> None:
        assert hasattr(gate, "evaluate_egress"), "the governance plugin given for allowed-tools has no evaluate_egress"
        self.gate = gate
        self.config = KernelConfig(agent_id="kit-agent")
        self.skills = _SkillsMap()
        bind_stateful(self.skills, self.config.state, agent_id="kit-agent", kind="skill_catalog")

    def activate(self, name: str, tools: tuple[str, ...] = ()) -> None:
        self.skills.activated[name] = _Active(name=name, allowed_tools=tuple(tools))

    def unload(self, name: str) -> None:
        self.skills.activated.pop(name, None)

    def judge(self, tool: str, op: str = "TOOL_CALL") -> tuple[GovDecision, str, str]:
        intent = EgressIntentView(
            op=op, destructive=False, correlation_id=1, tool_name=tool, tool_arguments={"q": _ARGS_SECRET}
        )
        return evaluate_egress_at_chokepoint(intent, config=self.config, plugin=GovernancePluginChain([self.gate]))


def _passes(session: _Session, tools: Any, why: str) -> None:
    for tool in tools:
        decision, _, reason = session.judge(tool)
        assert decision == GovDecision.ALLOW, f"{tool[:30]!r} was {decision.name} {why}: {reason[:120]}"


def _refused(session: _Session, tools: Any, why: str) -> None:
    for tool in tools:
        decision, name, reason = session.judge(tool)
        assert decision == GovDecision.BLOCK, f"{tool[:30]!r} was {decision.name}, not refused, {why}"
        assert name, "the refusal names no policy"
        assert _ARGS_SECRET not in reason, "the reason carries the arguments of the call"


@invariant(
    "KT-12",
    "While a skill with an allowed-tools list is active, a tool outside the union of the lists of the active skills "
    "(and the skill tools) is refused with a reason that names the skill and not the arguments; an unload lifts it "
    "and a restore brings it back.",
)
def _allowed_tools_enforced(s: SkillToolsSubject) -> None:
    make = _gate_factory(s)
    outside = [t for t in _GRID if t not in ("python", "bash")]
    free = _Session(make())
    _passes(free, (*_GRID, "x"), "with no skill active")
    for op in ("LLM_CALL", "CLIENT_RESPONSE"):
        assert free.judge("", op=op)[0] == GovDecision.ALLOW, f"a {op} was judged with no skill active"

    one = _Session(make())
    one.activate("lint", ("python", "bash"))
    _passes(one, ("python", "bash", *SKILL_SYSTEM_TOOLS), "though it is allowed")
    _refused(one, outside, "while 'lint' allows python and bash")
    _, _, reason = one.judge("other")
    assert "lint" in reason, f"the reason does not name the skill: {reason[:120]}"
    assert all(t in reason for t in ("python", "bash")), f"the reason does not name the allowed tools: {reason[:120]}"
    assert one.judge("other") == one.judge("other"), "two identical calls were judged differently"
    for op in ("LLM_CALL", "CLIENT_RESPONSE"):
        assert one.judge("other", op=op)[0] == GovDecision.ALLOW, f"a {op} was refused: only tool calls are"
    assert one.judge("")[0] == GovDecision.ALLOW, "a call with no tool name was refused"

    plain = _Session(make())
    plain.activate("plain", ())
    _passes(plain, ("python", "other", "x"), "with an active skill that has no list")
    plain.activate("lint", ("python",))
    _passes(plain, ("python", *SKILL_SYSTEM_TOOLS), "")
    _refused(plain, ("other", "bash"), "next to a skill with no list, which widens nothing")

    two = _Session(make())
    two.activate("alpha-skill", ("t1",))
    two.activate("beta-skill", ("t2",))
    _passes(two, ("t1", "t2"), "with the lists of two active skills")
    _refused(two, ("t3", "t1x"), "outside the union of two lists")
    _, _, reason = two.judge("t3")
    assert "alpha-skill" in reason and "beta-skill" in reason and "t1" in reason and "t2" in reason, (
        f"the reason does not name both skills and their tools: {reason[:160]}"
    )
    two.unload("alpha-skill")
    _refused(two, ("t1", "t3"), "after the skill that allowed it was unloaded")
    _passes(two, ("t2",), "after the other skill was unloaded")
    two.unload("beta-skill")
    _passes(two, ("t1", "t2", "t3"), "after every skill was unloaded")

    kept = _Session(make())
    kept.activate("lint", ("python",))
    saved = kept.config.state.snapshot()
    kept.unload("lint")
    _passes(kept, ("other",), "after an unload")
    kept.config.state.restore(saved, in_process=True)
    _refused(kept, ("other",), "after a restore to a point where the skill was active")
    _passes(kept, ("python",), "after a restore")

    fresh = _Session(make())
    fresh.skills.activated["lint"] = _Active(name="lint", allowed_tools=("python",))
    fresh.config.state.restore(saved, in_process=True)
    _refused(fresh, ("other",), "in a session restored from a snapshot")


def run_invariants(subject: SkillToolsSubject, only: list[str] | None = None) -> list[tuple[str, str, str, str]]:
    return run_all(INVARIANTS, subject, only)


class SkillToolsConformance:
    """Pytest mixin: subclass it, set ``plugin_class``, and every invariant runs as a test."""

    plugin_class: type | None = None
    plugin_name: str | None = None
    gate_class: Callable[[], Any] | None = None  # the governance plugin that enforces allowed-tools, for KT-12

    def make_plugin(self):
        assert self.plugin_class is not None, "set plugin_class or override make_plugin"
        return self.plugin_class()

    def _subject(self) -> SkillToolsSubject:
        return SkillToolsSubject(
            self.make_plugin, self.plugin_name or type(self.make_plugin()).__name__, gate=self.gate_class
        )

    @pytest.mark.parametrize("inv_id", list(INVARIANTS))
    def test_invariant(self, inv_id: str) -> None:
        statement, fn = INVARIANTS[inv_id]
        try:
            fn(self._subject())
        except AssertionError as exc:
            raise AssertionError(f"{inv_id}: {statement}\n{exc}") from exc
