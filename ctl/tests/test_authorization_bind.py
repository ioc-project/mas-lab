#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The Authorization infra rows: loaded, validated, and bound to the layers that name a policy."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.authorization import (
    AuthorizationBindError,
    inline_authorizations,
    policy_uses,
    uses_authorization,
)
from mas.ctl.infra.bind import BindError, bind_flavour
from mas.ctl.infra.identity_check import check, listing
from mas.ctl.infra.resolve import resolve_infra_refs
from mas.ctl.validate import validate_file
from mas.runtime.secrets import prepare_manifest

DOC = """\
apiVersion: infra/v1
kind: Authorization
metadata: {name: who-may-call}
spec:
  policies:
    - id: team
      provider: static
      params: {allow: ["did:key:alice"]}
    - id: staff
      provider: static
      params: {humans: ["did:key:ann"]}
    - id: both
      provider: all
      params: {policies: [team, staff]}
"""
ROWS: dict[str, dict[str, Any]] = {
    "team": {"id": "team", "provider": "static", "params": {"allow": ["did:key:alice"]}},
    "staff": {"id": "staff", "provider": "static", "params": {"humans": ["did:key:ann"]}},
}


def step(authorize: Any = "team", **params: Any) -> dict[str, Any]:
    named = {} if authorize is None else {"authorize": authorize}
    return {"layer": "identity", "for": ["llm"], "per": "destination", "priority": 10, "params": {**named, **params}}


def write(tmp_path: Path, text: str = DOC) -> Path:
    path = tmp_path / "authorization.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_session_that_names_no_policy_is_returned_untouched() -> None:
    resolved = ResolvedInfra(llm_stack=[step(None)], authorizations=dict(ROWS))
    assert not uses_authorization(resolved)
    assert inline_authorizations(resolved) is resolved
    assert inline_authorizations(None) is None


def test_a_policy_on_a_scheme_that_cannot_verify_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.library.standard.lib.identity import registry as identity_layer

    class SendsOnly:
        capabilities = frozenset({"present"})

    monkeypatch.setattr(identity_layer, "lookup_scheme", lambda name: SendsOnly)
    resolved = ResolvedInfra(
        agent_llm_pipelines={"desk": [step("team", scheme="sends-only")]}, authorizations=dict(ROWS)
    )
    with pytest.raises(
        AuthorizationBindError, match=r"policy 'team' needs a scheme that can verify, and 'sends-only' cannot"
    ):
        inline_authorizations(resolved)


def test_a_layer_gets_the_table_and_the_id_it_names_and_the_rows_are_not_shared() -> None:
    bound = inline_authorizations(
        ResolvedInfra(agent_llm_pipelines={"desk": [step("staff")]}, authorizations=dict(ROWS))
    )
    assert bound is not None
    named = bound.agent_llm_pipelines["desk"][0]["params"]["authorize"]
    assert named["policy"] == "staff"
    assert named["policies"] == {
        "team": {"provider": "static", "params": {"allow": ["did:key:alice"]}},
        "staff": {"provider": "static", "params": {"humans": ["did:key:ann"]}},
    }
    named["policies"]["team"]["params"]["allow"].append("did:key:eve")
    assert ROWS["team"]["params"]["allow"] == ["did:key:alice"]


def test_an_agent_chain_row_is_bound_and_a_second_bind_changes_nothing() -> None:
    chain = [
        {"row": "node", "type": "slim", "params": {"authorize": "team"}},
        {"row": "x", "type": "a2a-rpc", "params": {}},
    ]
    once = inline_authorizations(ResolvedInfra(agent_chains={"ops": chain}, authorizations=dict(ROWS)))
    assert once is not None
    assert once.agent_chains["ops"][0]["params"]["authorize"]["policy"] == "team"
    assert "authorize" not in once.agent_chains["ops"][1]["params"]
    assert inline_authorizations(once) is once and policy_uses(once)["team"][0]["agent"] == "ops"


def test_a_policy_no_row_declares_names_the_layer_and_the_known_policies() -> None:
    resolved = ResolvedInfra(agent_llm_pipelines={"desk": [step("nobody")]}, authorizations=dict(ROWS))
    with pytest.raises(AuthorizationBindError) as err:
        inline_authorizations(resolved)
    text = str(err.value)
    assert "nobody" in text and "bind.agents.desk.llm" in text and "staff" in text and "team" in text
    with pytest.raises(AuthorizationBindError, match="no Authorization row declares .*known: none"):
        inline_authorizations(ResolvedInfra(llm_stack=[step("team")]))
    for blank in ("", "  "):
        with pytest.raises(AuthorizationBindError, match="names no policy"):
            inline_authorizations(ResolvedInfra(llm_stack=[step(blank)], authorizations=dict(ROWS)))


def test_a_flavour_binds_a_policy_through_a_chain_row_and_a_dangling_one_is_a_bind_error() -> None:
    rows = prepare_manifest(
        {
            "node": {
                "protocol": "slim",
                "url": "http://127.0.0.1:46357",
                "identity": "acme/lab/desk",
                "secret": {"secret": "slim"},
                "authorize": "team",
                "usage": ["connect", "listen"],
            }
        }
    )
    flavour = {"bind": {"agent_comm": ["node"], "usage": ["connect", "listen"]}}
    bound = bind_flavour(ResolvedInfra(applications=rows, authorizations=dict(ROWS)), flavour, agent_ids=["desk"])
    assert bound.agent_chains["desk"][0]["params"]["authorize"]["policy"] == "team"
    with pytest.raises(BindError, match="policy 'team', which no Authorization row declares"):
        bind_flavour(ResolvedInfra(applications=rows), flavour, agent_ids=["desk"])
    override = {"bind": {**flavour["bind"], "agents": {"desk": {"params": {"node": {"authorize": "staff"}}}}}}
    swapped = bind_flavour(ResolvedInfra(applications=rows, authorizations=dict(ROWS)), override, agent_ids=["desk"])
    assert swapped.agent_chains["desk"][0]["params"]["authorize"]["policy"] == "staff"


def test_the_kind_loads_from_a_file_and_merges_by_id(tmp_path: Path) -> None:
    resolved = resolve_infra_refs([str(write(tmp_path))], anchor=tmp_path, catalog=True)
    assert sorted(resolved.authorizations) == ["both", "staff", "team"]
    assert resolved.authorizations["team"]["params"] == {"allow": ["did:key:alice"]}
    other = tmp_path / "other.yaml"
    other.write_text(DOC.replace('"did:key:alice"', '"did:key:bob"'), encoding="utf-8")
    later = resolve_infra_refs([str(write(tmp_path)), str(other)], anchor=tmp_path, catalog=True)
    assert later.authorizations["team"]["params"] == {"allow": ["did:key:bob"]}  # the later row of an id wins


def test_a_policy_id_declared_twice_in_one_document_is_refused(tmp_path: Path) -> None:
    twice = DOC + "    - id: team\n      provider: static\n      params: {allow: []}\n"
    with pytest.raises(Exception, match="a policy id is declared twice"):
        resolve_infra_refs([str(write(tmp_path, twice))], anchor=tmp_path, catalog=True)
    result = validate_file(write(tmp_path, twice), kind="infra", strict=True)
    assert not result.ok and any("declared twice" in i.message for i in result.issues)


def test_validate_checks_the_kind_against_the_schema_and_the_providers(tmp_path: Path) -> None:
    assert validate_file(write(tmp_path), kind="infra", strict=True).ok
    bad = DOC.replace("provider: static\n      params: {allow:", "provider: ldap\n      params: {allow:", 1)
    broken = validate_file(write(tmp_path, bad), kind="infra", strict=True)
    assert not broken.ok and any("provider 'ldap' is not an installed authorizer" in i.message for i in broken.issues)
    wrong = DOC.replace('{allow: ["did:key:alice"]}', "{allow: oops}")
    assert any("params" in i.message for i in validate_file(write(tmp_path, wrong), kind="infra").issues)
    dangling = DOC.replace("[team, staff]", "[team, ghost]")
    named = validate_file(write(tmp_path, dangling), kind="infra")
    assert any("names 'ghost', which is not declared" in i.message for i in named.issues)
    loop = DOC.replace("[team, staff]", "[both]")
    assert any("names itself" in i.message for i in validate_file(write(tmp_path, loop), kind="infra").issues)
    unknown_key = DOC.replace(
        "provider: static\n      params: {allow:", "provider: static\n      who: x\n      params: {allow:", 1
    )
    assert not validate_file(write(tmp_path, unknown_key), kind="infra", strict=True).ok


def test_identity_check_and_list_show_the_policies_and_their_problems() -> None:
    chain = [{"row": "node", "type": "slim", "params": {"authorize": "team"}}]
    bound = inline_authorizations(ResolvedInfra(agent_chains={"ops": chain}, authorizations=dict(ROWS)))
    assert bound is not None
    shown = listing(bound, ["ops"])["policies"]
    assert [(p["id"], p["provider"], [u["agent"] for u in p["used_by"]]) for p in shown] == [
        ("team", "static", ["ops"]),
        ("staff", "static", []),
    ]
    assert check(bound, None, {}, ["ops"])["ok"] is True
    broken = {**ROWS, "bad": {"id": "bad", "provider": "ldap", "params": {}}}
    report = check(ResolvedInfra(authorizations=broken), None, {}, [])
    assert report["ok"] is False and "provider 'ldap' is not an installed authorizer" in report["problems"][0]


def test_a_session_with_no_authorization_loads_no_authorization_library() -> None:
    code = (
        "import sys; import mas.ctl.cli.main; from mas.ctl.infra.bind import bind_flavour;"
        "from mas.ctl.compose.models import ResolvedInfra;"
        "bind_flavour(ResolvedInfra(), {}, agent_ids=['a']);"
        "bad=[m for m in sys.modules if m.startswith('mas.library.standard.lib.authorize')];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_release_layer_on_a_listen_row_names_the_policy_that_decides_who_may_receive() -> None:
    """A listen row is bound like a chain: ``authorize: <id>`` becomes the table, whatever the provider is."""
    row = {
        "protocol": "a2a",
        "usage": "listen",
        "url": "http://127.0.0.1:9100",
        "pipeline": [{"layer": "release", "params": {"authorize": "team", "policy": {"plugin": "deny-pattern"}}}],
    }
    resolved = ResolvedInfra(applications={"desk": row}, authorizations=dict(ROWS))
    assert uses_authorization(resolved)
    assert policy_uses(resolved) == {}  # named by id: not yet inlined
    bound = inline_authorizations(resolved)
    assert bound is not None
    named = bound.applications["desk"]["pipeline"][0]["params"]["authorize"]
    assert named["policy"] == "team" and named["policies"]["team"]["provider"] == "static"
    assert bound.applications["desk"]["pipeline"][0]["params"]["policy"] == {"plugin": "deny-pattern"}
    with pytest.raises(AuthorizationBindError, match="no Authorization row declares"):
        inline_authorizations(
            ResolvedInfra(applications={"desk": {**row, "pipeline": [step("nope")]}}, authorizations=dict(ROWS))
        )
