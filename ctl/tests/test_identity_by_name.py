#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``bind.identity`` and ``bind.authorize``: a Flavour names the solution and who may call whom, ctl writes the rows."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("cryptography")

from mas.ctl.compile import compile_manifest, render_header
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra import by_name
from mas.ctl.infra.bind import BindError, bind_session
from mas.ctl.infra.by_name import ByNameError, plan
from mas.ctl.infra.issue import issue_subjects
from mas.ctl.secrets import build_resolver
from mas.ctl.secrets.per_agent import set_generation
from mas.ctl.validate import validate_data
from mas.library.standard.lib import authorize
from mas.runtime.secrets import set_process_resolver

ROWS = {"desk": {"protocol": "local-group", "identity": "acme/lab/desk", "usage": ["connect", "listen"]}}
AUTHORIZE = {"committee": {"allow": ["chair", "members"]}}


@pytest.fixture(autouse=True)
def _reset():
    yield
    set_generation(None)
    set_process_resolver(None)


def session(n: int) -> tuple[list[str], dict[str, list[str]]]:
    members = [f"member-{i}" for i in range(1, n + 1)]
    return ["chair", "eve", *members], {"committee": ["chair"], "members": members}


def flavour(identity: Any = "did-key", authorize_: Any = AUTHORIZE) -> dict[str, Any]:
    bind: dict[str, Any] = {"agent_comm": ["desk"], "identity": identity}
    if authorize_ is not None:
        bind["authorize"] = authorize_
    return {"bind": bind}


def bind(tmp_path: Path, n: int, spec: dict[str, Any] | None = None) -> tuple[ResolvedInfra, Path]:
    store = tmp_path / "store"
    set_process_resolver(build_resolver(directory=store, store="file", generate=()))
    ids, groups = session(n)
    return bind_session(ResolvedInfra(applications=dict(ROWS)), spec or flavour(), agent_ids=ids, groups=groups), store


def decide(bound: ResolvedInfra, target: str, subject: str) -> bool:
    step = bound.agent_chains[target][-1]
    return asyncio.run(authorize.build(step["params"]["authorize"]).decide(subject, {})).allow


def subject_of(bound: ResolvedInfra, agent: str) -> str:
    return next(iter(issue_subjects(bound, record=by_name.RECORD)[agent].values()))


# --- the plan: names, groups, mistakes -------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 10, 1000])
def test_a_group_is_one_policy_whatever_its_size(n: int) -> None:
    """Kills: one policy or one entry per member."""
    ids, groups = session(n)
    started = time.perf_counter()
    found = plan(flavour()["bind"], ids, groups)
    assert time.perf_counter() - started < 2
    assert found is not None
    assert list(found.allow) == ["authorize-committee"]
    assert found.allow["authorize-committee"] == tuple(sorted(["chair", *groups["members"]]))
    assert found.policy_of == {"chair": "authorize-committee"}


def test_nothing_named_is_no_plan() -> None:
    assert plan({"agent_comm": ["desk"]}, ["a"], {}) is None


@pytest.mark.parametrize(
    ("bind_", "text"),
    [
        ({"identity": "did-key", "authorize": {"nobody": {"allow": ["chair"]}}}, "'nobody'.*no agent or group"),
        ({"identity": "did-key", "authorize": {"chair": {"allow": ["ghost"]}}}, "'ghost'.*no agent or group"),
        ({"authorize": {"chair": {"allow": ["eve"]}}}, "needs bind.identity"),
        (
            {"identity": "did-key", "authorize": {"committee": {"allow": []}, "chair": {"allow": []}}},
            "covered by 'committee' and by 'chair'",
        ),
    ],
)
def test_a_name_that_does_not_exist_is_refused_with_what_is_known(bind_: dict[str, Any], text: str) -> None:
    ids, groups = session(2)
    with pytest.raises(ByNameError, match=text):
        plan(bind_, ids, groups)


# --- the schema ------------------------------------------------------------------------------------------------------


def doc(**bind_: Any) -> dict[str, Any]:
    return {"apiVersion": "flavour/v1", "kind": "Flavour", "metadata": {"name": "f"}, "spec": {"bind": bind_}}


@pytest.mark.parametrize(
    "bind_",
    [
        {"identity": "did-key", "authorize": AUTHORIZE},
        {"identity": {"scheme": "agentbridge", "params": {"audience": "x"}}, "authorize": {"a": {"allow": []}}},
    ],
)
def test_the_schema_accepts_the_forms(bind_: dict[str, Any]) -> None:
    assert validate_data(doc(**bind_), kind="flavour", source="t").ok


@pytest.mark.parametrize(
    "bind_",
    [
        {"identity": ""},
        {"identity": {"params": {}}},
        {"identity": {"scheme": "did-key", "params": {"key": {"secret": "mine"}}}},
        {"identity": "did-key", "authorize": {"a": {}}},
        {"identity": "did-key", "authorize": {"a": {"allow": [1]}}},
        {"identity": "did-key", "authorize": {"a": {"allow": ["b"], "humans": ["c"]}}},
        {"identity": "did-key", "authorize": {}},
    ],
)
def test_the_schema_refuses_the_rest(bind_: dict[str, Any]) -> None:
    assert not validate_data(doc(**bind_), kind="flavour", source="t").ok


# --- the bind: keys, subjects, policies ------------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", ["did-key", "agentbridge"])
@pytest.mark.parametrize("n", [1, 10, 1000])
def test_names_become_keys_policies_and_layers_at_any_count(tmp_path: Path, scheme: str, n: int) -> None:
    """Kills: a shared key; a policy per agent; an allowed name left unresolved; a slow or quadratic bind."""
    started = time.perf_counter()
    bound, store = bind(tmp_path, n, flavour(scheme))
    elapsed = time.perf_counter() - started
    ids, _ = session(n)
    assert elapsed < 60
    keys = sorted(p.name for p in store.iterdir() if p.name.startswith(by_name.KEY_BASE + "-"))
    assert keys == sorted(f"{by_name.KEY_BASE}-{a}" for a in ids)  # one key each, made by ctl
    assert len({(store / k).read_bytes() for k in keys}) == len(ids)
    row = bound.identities[by_name.RECORD]
    assert row["scheme"] == scheme and row["params"]["key"] == {"per_agent_secret": by_name.KEY_BASE}
    assert list(bound.authorizations) == ["authorize-committee"]
    for agent in ids:
        step = bound.agent_chains[agent][-1]
        assert step["type"] == "identity" and step["params"]["scheme"] == scheme
        assert ("authorize" in step["params"]) == (agent == "chair")
    # the chair admits itself and every member, nobody else
    members = [f"member-{i}" for i in range(1, n + 1)]
    assert decide(bound, "chair", subject_of(bound, "chair"))
    assert decide(bound, "chair", subject_of(bound, members[-1]))
    assert not decide(bound, "chair", subject_of(bound, "eve"))
    assert not decide(bound, "chair", "did:key:z6MkunknownUnknownUnknownUnknownUnknownUnknown")


def test_no_key_value_is_in_the_bound_rows(tmp_path: Path) -> None:
    """Kills: a key copied into a row, a policy or a layer (agents never see keys)."""
    bound, store = bind(tmp_path, 3)
    text = repr((bound.identities, bound.authorizations, bound.agent_chains))
    for path in store.iterdir():
        if path.name.startswith(by_name.KEY_BASE + "-"):
            assert path.read_text().strip() not in text


def test_swapping_the_scheme_changes_one_line(tmp_path: Path) -> None:
    """Kills: a scheme name leaking into the rows beyond the one record."""
    a, _ = bind(tmp_path / "a", 3, flavour("did-key"))
    b, _ = bind(tmp_path / "b", 3, flavour("agentbridge"))
    swap = lambda r: str(r.agent_chains["chair"][-1]["params"]["scheme"])  # noqa: E731
    assert (swap(a), swap(b)) == ("did-key", "agentbridge")
    assert {k: v for k, v in a.identities[by_name.RECORD].items() if k != "scheme"} == {
        k: v for k, v in b.identities[by_name.RECORD].items() if k != "scheme"
    }
    assert a.authorizations.keys() == b.authorizations.keys()


def test_an_allowed_list_is_shared_between_layers(tmp_path: Path) -> None:
    """Kills: the member list copied for each layer (1000 agents x 1000 subjects)."""
    bound, _ = bind(
        tmp_path, 5, flavour(authorize_={"committee": {"allow": ["members"]}, "eve": {"allow": ["members"]}})
    )
    one = bound.agent_chains["chair"][-1]["params"]["authorize"]["policies"]
    two = bound.agent_chains["eve"][-1]["params"]["authorize"]["policies"]
    assert one["authorize-committee"]["params"]["allow"] is two["authorize-eve"]["params"]["allow"]


def test_a_chain_with_its_own_identity_row_keeps_it() -> None:
    chain = [{"row": "mine", "type": "identity", "params": {"identity": "x"}, "usage": ["connect"], "chain": "c"}]
    resolved = ResolvedInfra(agent_chains={"chair": chain})
    got = by_name.apply(resolved, plan(flavour(authorize_={"chair": {"allow": ["eve"]}})["bind"], ["chair", "eve"], {}))
    assert chain == got.agent_chains["chair"]


def test_a_row_the_infra_already_declares_is_refused(tmp_path: Path) -> None:
    set_process_resolver(build_resolver(directory=tmp_path / "s", store="file", generate=()))
    ids, groups = session(2)
    infra = ResolvedInfra(applications=dict(ROWS), identities={by_name.RECORD: {"id": "x", "scheme": "did-key"}})
    with pytest.raises(BindError, match="which an infra file also declares"):
        bind_session(infra, flavour(), agent_ids=ids, groups=groups)


def test_a_scheme_that_is_not_installed_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BindError, match="not an installed identity scheme"):
        bind(tmp_path, 2, flavour("no-such-scheme"))


def test_a_scheme_whose_card_declares_no_key_generator_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(by_name, "_cards", lambda plugin_type, name=None: [])
    with pytest.raises(BindError, match="declares no key_generator"):
        bind(tmp_path, 2)


def test_the_generator_and_the_list_provider_come_from_the_cards() -> None:
    assert by_name.key_generator("did-key") == "ed25519-seed"
    assert by_name.subject_list_provider() == ("static", "allow")


def test_an_allowed_agent_without_a_chain_is_refused(tmp_path: Path) -> None:
    spec = flavour(authorize_={"eve": {"allow": ["chair"]}})
    spec["bind"]["agents"] = {"eve": {"agent_comm": ["desk"]}}
    spec["bind"].pop("agent_comm")
    with pytest.raises(BindError, match="no chain"):
        bind(tmp_path, 1, spec)


def test_without_a_file_store_nothing_is_made_and_the_missing_key_is_named() -> None:
    set_generation(None)
    ids, groups = session(1)
    with pytest.raises(BindError, match="could not issue .SecretMissing"):
        bind_session(ResolvedInfra(applications=dict(ROWS)), flavour(), agent_ids=ids, groups=groups)


# --- compile shows the expansion -------------------------------------------------------------------------------------


def test_compile_prints_the_rows_the_names_stand_for(tmp_path: Path) -> None:
    for name in ("chair", "member"):
        (tmp_path / f"{name}.yaml").write_text(
            f"apiVersion: mas/v1\nkind: Agent\nmetadata: {{name: {name}}}\n"
            "spec:\n  description: d\n  models: [{model: gpt-4o-mini}]\n",
            encoding="utf-8",
        )
    mas = {
        "apiVersion": "mas/v1",
        "kind": "MAS",
        "metadata": {"name": "m"},
        "spec": {
            "agency": {
                "agents": [{"id": "chair", "ref": "./chair.yaml"}, {"id": "member", "ref": "./member.yaml", "count": 3}]
            }
        },
    }
    path = tmp_path / "mas.yaml"
    path.write_text(yaml.safe_dump(mas), encoding="utf-8")
    spec = flavour(authorize_={"chair": {"allow": ["member"]}})
    compiled = compile_manifest(path, fill_defaults=False, flavour_spec=spec)
    header = render_header(compiled)
    assert "Identity row 'by-name': scheme did-key" in header
    assert "4 agents" in header
    assert "Authorization row 'authorize-chair' (static): the subjects ctl issued to member (3 agents)" in header
    assert "authorize: authorize-chair on the identity layer of 1 agents (chair)" in header
    bad = flavour(authorize_={"chair": {"allow": ["ghost"]}})
    with pytest.raises(Exception, match="ghost"):
        compile_manifest(path, fill_defaults=False, flavour_spec=bad)
    assert "Identity row" not in render_header(compile_manifest(path, fill_defaults=False, flavour_spec={}))
