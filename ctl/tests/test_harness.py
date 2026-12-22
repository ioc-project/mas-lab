#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``bind.agents.<id>.harness``: validation, binding, compile, and an agent that answers through an
attached harness (a fake A2A agent served in-process on the loopback)."""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner
from mas.ctl.compile import CompileError, compile_manifest, render_header
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.harness import HarnessError
from mas.ctl.harness.attach import harness_loop
from mas.ctl.infra.bind import BindError, bind_flavour
from mas.ctl.session.exposure import close_exposures, expose_agent
from mas.ctl.session.loop import loop_from_spec
from mas.runtime.contracts.agent_loop import LoopReply, LoopTask


def _port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class FakeHarness:
    """The third-party agent: it answers every task with ``fake:<task>``."""

    loop_id = "fake"

    def __init__(self) -> None:
        self.seen: list[LoopTask] = []

    def run(self, task: LoopTask) -> LoopReply:
        self.seen.append(task)
        return LoopReply(text=f"fake:{task.text}", context_id=task.context_id)

    def close(self) -> None:
        pass


@pytest.fixture
def fake_a2a():
    """A fake A2A agent on the loopback; yields its url and the harness that answers."""
    fake, url = FakeHarness(), f"http://127.0.0.1:{_port()}"
    exposure = expose_agent(
        None,
        {"metadata": {"name": "remote"}, "spec": {"description": "a harness"}},
        {"protocol": "a2a", "usage": "listen", "url": url},
        loop=fake,
    )
    try:
        yield SimpleNamespace(url=url, fake=fake)
    finally:
        close_exposures([exposure])


def agent(name: str = "coder") -> dict:
    return {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": name},
        "spec": {"description": "writes code"},
    }


def endpoint(url: str = "http://127.0.0.1:9/a2a", **extra: Any) -> dict:
    return {"protocol": "a2a", "url": url, "usage": "connect", **extra}


def bound(endpoints: dict, *, agent_id: str = "coder", harness: str = "claude-code") -> ResolvedInfra:
    infra = ResolvedInfra(applications=endpoints)
    return bind_flavour(infra, {"bind": {"agents": {agent_id: {"harness": harness}}}}, agent_ids=[agent_id])


# --- the Flavour bind -------------------------------------------------------------------------------------------


def test_bind_agents_harness_names_an_application_endpoint() -> None:
    assert bound({"claude-code": endpoint()}).agent_harness == {"coder": "claude-code"}
    with pytest.raises(BindError, match=r"names 'missing', which is no Application endpoint.*later stage"):
        bound({"claude-code": endpoint()}, harness="missing")


def test_a_harness_binding_may_sit_beside_an_agent_keyed_row_and_no_other_entry_may() -> None:
    rows = {"coder": {"protocol": "a2a", "url": "http://127.0.0.1:1", "usage": "listen"}, "tool": endpoint()}
    assert bound(rows, harness="tool").agent_harness == {"coder": "tool"}
    other = {"bind": {"agents": {"coder": {"harness": "tool", "llm": {"stack": "s"}}}}}
    with pytest.raises(BindError, match="cannot also link it"):
        bind_flavour(ResolvedInfra(applications=rows), other, agent_ids=["coder"])


# --- the loop ---------------------------------------------------------------------------------------------------


def test_an_agent_answers_through_the_attached_harness(fake_a2a, tmp_path: Path) -> None:
    infra = bound({"claude-code": endpoint(fake_a2a.url)})
    served = harness_loop(agent(), infra, agent_id="coder", name="claude-code")
    assert served["spec"]["loop"] == {"type": "a2a-harness", "params": {"url": fake_a2a.url}}
    host = loop_from_spec(served, manifest_dir=tmp_path)
    try:
        reply = host.loop.run(LoopTask(text="the diff", context_id="c-1"))
    finally:
        host.close()
    assert reply.text == "fake:the diff"
    assert [t.context_id for t in fake_a2a.fake.seen] == ["c-1"]


def test_an_agent_with_its_own_loop_cannot_also_be_bound_to_a_harness() -> None:
    own = agent()
    own["spec"]["loop"] = "stdio-harness"
    with pytest.raises(HarnessError, match="Agent 'coder' has spec.loop and is bound to a harness"):
        harness_loop(own, bound({"claude-code": endpoint()}), agent_id="coder", name="claude-code")


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (endpoint(usage="listen"), "usage: connect"),
        (endpoint(protocol="http"), "protocol: a2a with a url"),
        ({"protocol": "a2a", "usage": "connect"}, "protocol: a2a with a url"),
    ],
)
def test_an_endpoint_that_cannot_be_attached_is_refused(row: dict, message: str) -> None:
    infra = ResolvedInfra(applications={"claude-code": row}, agent_harness={"coder": "claude-code"})
    with pytest.raises(HarnessError, match=message):
        harness_loop(agent(), infra, agent_id="coder", name="claude-code")


def test_a_kernel_entry_point_refuses_an_agent_bound_to_a_harness() -> None:
    from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime

    infra = bound({"claude-code": endpoint()})
    with pytest.raises(ValueError, match="Agent 'coder' is bound to a harness.*only `mas-ctl serve` hosts"):
        instantiate_runtime(InstantiationOptions(agent_manifest=agent(), resolved_infra=infra))


# --- compile ----------------------------------------------------------------------------------------------------


def test_compile_lists_the_fields_a_harness_applies_and_the_ones_it_does_not(tmp_path: Path) -> None:
    path = tmp_path / "coder.yaml"
    path.write_text(yaml.safe_dump(agent()), encoding="utf-8")
    infra = ResolvedInfra(applications={"claude-code": endpoint("http://127.0.0.1:9/a2a")})
    flavour = {"bind": {"agents": {"coder": {"harness": "claude-code"}}}}
    compiled = compile_manifest(path, fill_defaults=False, resolved_infra=infra, flavour_spec=flavour)
    assert compiled.harness_lines == [
        "harness: agent coder -> endpoint claude-code (attached) -> loop a2a-harness at http://127.0.0.1:9/a2a; "
        "fields applied: name, description; "
        "not applied: instructions, model, tools, skills, permissions, limits, loop"
    ]
    assert "# harness: agent coder -> endpoint claude-code" in render_header(compiled)
    with pytest.raises(CompileError, match="which is no Application endpoint"):
        compile_manifest(path, fill_defaults=False, resolved_infra=ResolvedInfra(), flavour_spec=flavour)
    assert compile_manifest(path, fill_defaults=False, resolved_infra=infra).harness_lines == []  # not bound


def test_compile_of_a_mas_with_a_member_that_has_no_agent_spec(tmp_path: Path) -> None:
    (tmp_path / "planner.yaml").write_text(yaml.safe_dump(agent("planner")), encoding="utf-8")
    mas = {
        "apiVersion": "mas/v1",
        "kind": "MAS",
        "metadata": {"name": "team"},
        "spec": {
            "agency": {
                "agents": [{"id": "planner", "ref": "./planner.yaml"}, {"id": "coder", "endpoint": "claude-code"}]
            }
        },
    }
    path = tmp_path / "team.yaml"
    path.write_text(yaml.safe_dump(mas), encoding="utf-8")
    infra = ResolvedInfra(applications={"claude-code": endpoint("http://127.0.0.1:9/a2a")})
    flavour = {"bind": {"agents": {"coder": {"harness": "claude-code"}}}}
    compiled = compile_manifest(path, fill_defaults=False, resolved_infra=infra, flavour_spec=flavour)
    assert compiled.harness_lines == [
        "harness: agent coder (external, no Agent spec) -> endpoint claude-code (attached) "
        "-> loop a2a-harness at http://127.0.0.1:9/a2a; fields applied: name, description (from the endpoint row)"
    ]
    assert compiled.agent_ids == ["planner"]  # the member with a spec is compiled as before
    assert compiled.member_lines == [
        "member planner: Agent spec ./planner.yaml, run natively",
        "member coder: endpoint, Application row 'claude-code' (attached), run behind our front by a2a-harness on "
        "'claude-code'",
    ]
    header = render_header(compiled)
    assert "# member planner: Agent spec ./planner.yaml, run natively" in header
    called = compile_manifest(path, fill_defaults=False, resolved_infra=infra)  # no harness bound
    assert called.member_lines[1] == "member coder: endpoint, Application row 'claude-code', called as it is"
    assert called.harness_lines == []
    with pytest.raises(CompileError) as refused:  # the endpoint names no Application row
        compile_manifest(path, fill_defaults=False, resolved_infra=ResolvedInfra(refs=["infra.yaml"]))
    text = str(refused.value)
    assert "agency entry 'coder' has endpoint 'claude-code'" in text and "infra searched: infra.yaml" in text
    assert "add an Application row 'claude-code'" in text and "`ref: ./coder.yaml`" in text


def test_an_agency_entry_is_exactly_one_of_ref_endpoint_or_inline() -> None:
    from mas.ctl.validate import validate_data

    def issues(entry: dict) -> list[str]:
        doc = {
            "apiVersion": "mas/v1",
            "kind": "MAS",
            "metadata": {"name": "t"},
            "spec": {"agency": {"agents": [entry]}},
        }
        return [i.message for i in validate_data(doc, kind="MAS").issues if i.level == "error"]

    assert not issues({"id": "a", "ref": "./a.yaml"})
    assert not issues({"id": "a", "endpoint": "claude-code"})
    assert issues({"id": "a"})  # none of the three
    assert issues({"id": "a", "ref": "./a.yaml", "endpoint": "claude-code"})  # two of them


def test_validate_fails_an_endpoint_that_names_no_row(tmp_path: Path) -> None:
    from mas.ctl.cli.commands.validate import validate_cmd

    mas = {
        "apiVersion": "mas/v1",
        "kind": "MAS",
        "metadata": {"name": "team"},
        "spec": {"agency": {"agents": [{"id": "coder", "endpoint": "claude-code"}]}},
    }
    path = tmp_path / "team.yaml"
    path.write_text(yaml.safe_dump(mas), encoding="utf-8")
    infra = ResolvedInfra(refs=["infra.yaml"], applications={})
    with (
        patch("mas.ctl.infra.resolve.resolve_infra_refs", return_value=infra),
        patch("mas.ctl.workspace.config.WorkspaceConfig.load", return_value=SimpleNamespace(effective_infra_refs=[])),
    ):
        refused = CliRunner().invoke(validate_cmd, [str(path), "--no-resolve-refs"])
    assert refused.exit_code != 0
    assert "agency entry 'coder' has endpoint 'claude-code'" in refused.output


# --- serve ------------------------------------------------------------------------------------------------------


def _serve_files(tmp_path: Path, url: str, *, bind: dict | None = None) -> list[str]:
    files = {
        "coder.yaml": agent(),
        "app.yaml": {
            "apiVersion": "infra/v1",
            "kind": "Application",
            "metadata": {"name": "app"},
            "spec": {
                "endpoints": {
                    "coder": {"protocol": "a2a", "usage": "listen", "url": "http://127.0.0.1:9"},
                    "claude-code": endpoint(url),
                }
            },
        },
        "flavour.yaml": {
            "apiVersion": "flavour/v1",
            "kind": "Flavour",
            "metadata": {"name": "f"},
            "spec": {"bind": bind or {"agents": {"coder": {"harness": "claude-code"}}}},
        },
    }
    for name, doc in files.items():
        (tmp_path / name).write_text(yaml.safe_dump(doc), encoding="utf-8")
    return [
        str(tmp_path / "coder.yaml"),
        "--infra-ref",
        str(tmp_path / "app.yaml"),
        "--flavour",
        str(tmp_path / "flavour.yaml"),
        "--no-control",
    ]


def test_serve_hosts_an_agent_whose_loop_is_the_bound_harness(fake_a2a, tmp_path: Path) -> None:
    from mas.ctl.cli.commands import serve as serve_cmd
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    answers: list[str] = []
    loops: list[Any] = []

    def fake_expose(instance, manifest, endpoint, *, loop=None, **_):
        loops.append(loop)
        answers.append(loop.run(LoopTask(text="ping", context_id="c")).text)

    with patch.object(serve_cmd, "expose_agent", fake_expose):
        result = CliRunner().invoke(serve_agent_cmd, _serve_files(tmp_path, fake_a2a.url))
    assert result.exit_code == 0, result.output
    assert answers == ["fake:ping"]
    assert loops[0].loop_id == "a2a-harness"


def test_serve_refuses_a_bound_name_that_is_no_endpoint(fake_a2a, tmp_path: Path) -> None:
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    args = _serve_files(tmp_path, fake_a2a.url, bind={"agents": {"coder": {"harness": "nowhere"}}})
    result = CliRunner().invoke(serve_agent_cmd, args)
    assert result.exit_code != 0
    assert "names 'nowhere', which is no Application endpoint" in result.output
    assert "Traceback" not in result.output


def _serve_external(tmp_path: Path, url: str, **row: Any) -> list[str]:
    args = _serve_files(tmp_path, url)
    doc = yaml.safe_load((tmp_path / "app.yaml").read_text())
    doc["spec"]["endpoints"]["claude-code"].update(row)
    (tmp_path / "app.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return ["coder", *args[1:]]  # a name, no Agent file: the file argument is replaced


def _serve_member(tmp_path: Path, args: list[str]) -> tuple[Any, list[dict]]:
    from mas.ctl.cli.commands import serve as serve_cmd
    from mas.ctl.cli.commands.serve import serve_agent_cmd

    cards: list[dict] = []

    def fake_expose(instance, manifest, endpoint, *, loop=None, **_):
        cards.append({"name": manifest["metadata"]["name"], "description": manifest["spec"]["description"]})
        cards.append({"answer": loop.run(LoopTask(text="ping", context_id="c")).text})

    with patch.object(serve_cmd, "expose_agent", fake_expose):
        return CliRunner().invoke(serve_agent_cmd, args), cards


def test_serve_hosts_a_member_that_has_no_agent_file(fake_a2a, tmp_path: Path) -> None:
    args = _serve_external(tmp_path, fake_a2a.url, description="Claude Code, writes code")
    (tmp_path / "coder.yaml").unlink()  # there is no Agent file for `coder`
    result, cards = _serve_member(tmp_path, args)
    assert result.exit_code == 0, result.output
    assert cards == [{"name": "coder", "description": "Claude Code, writes code"}, {"answer": "fake:ping"}]


def test_a_member_with_no_agent_file_and_no_description_gets_a_default_card(fake_a2a, tmp_path: Path) -> None:
    args = _serve_external(tmp_path, fake_a2a.url)
    (tmp_path / "coder.yaml").unlink()
    _result, cards = _serve_member(tmp_path, args)
    assert cards[0] == {"name": "coder", "description": "agent run by the harness claude-code"}


def test_serve_refuses_a_name_that_is_no_file_and_has_no_harness(fake_a2a, tmp_path: Path) -> None:
    args = _serve_external(tmp_path, fake_a2a.url)
    (tmp_path / "coder.yaml").unlink()
    flavour = tmp_path / "flavour.yaml"
    flavour.write_text(
        yaml.safe_dump(
            {
                "apiVersion": "flavour/v1",
                "kind": "Flavour",
                "metadata": {"name": "f"},
                "spec": {"bind": {"usage": "connect"}},
            }
        )
    )
    result, _cards = _serve_member(tmp_path, args)
    assert result.exit_code != 0
    assert "'coder' is no Agent file, and no harness is bound to it" in result.output


def test_a_member_with_an_endpoint_is_reached_at_that_row() -> None:
    from mas.ctl.executor.mas_session import direct_peer_routes

    class Registry:
        def create(self, _kind: str, binding: dict) -> str:
            return binding["params"]["url"]

    infra = ResolvedInfra(applications={"claude-code": endpoint("http://127.0.0.1:9/a2a")})
    routes = direct_peer_routes(Registry(), infra, ["coder", "other"], {"coder": "claude-code"})
    assert list(routes) == ["coder"] and routes["coder"].handler == "http://127.0.0.1:9/a2a"
