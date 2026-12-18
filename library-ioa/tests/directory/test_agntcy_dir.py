#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``agntcy-dir`` over a fake client (``MemoryBackend`` or a stub that fails): no Directory, no network, no SDK."""

from __future__ import annotations

import pytest
from library_ioa.plugins.directory import agntcy_dir
from library_ioa.plugins.directory.agntcy_dir import AgntcyDir, MemoryBackend, agent_record
from mas.ctl.directory import DirectoryError, directory_class, open_directory
from mas.runtime.secrets import SecretRef

TOKEN = "tok-canary-91"
CARD = {"name": "chair", "url": "http://127.0.0.1:9000"}
RECORD = {
    "name": "chair",
    "version": "1",
    "authors": ["me"],
    "skills": [{"name": "a/b", "id": 1}],
    "domains": [{"name": "c/d"}],
}


def make(memory=None, params=None, reveal=lambda ref: TOKEN, seen=None):
    memory = memory or MemoryBackend()

    def factory(settings, timeout):
        if seen is not None:
            seen.append((dict(settings), timeout))
        return memory

    return AgntcyDir(params or {}, reveal, client_factory=factory)


class Failing:
    """A client whose calls raise ``exc``."""

    def __init__(self, exc):
        self.exc = exc

    def cids(self, *args):
        raise self.exc

    pull = push = delete = cids


class GrpcError(Exception):
    def __init__(self, name):
        super().__init__(f"details with {TOKEN}")
        self._name = name

    def code(self):
        return type("Code", (), {"name": self._name})()


def test_publish_then_search_gives_the_record_with_its_id():
    directory = make()
    cid = directory.publish(RECORD)
    (found,) = directory.search({"name": "chair", "version": "1", "author": "me"})
    assert found["id"] == cid and found["authors"] == ["me"] and found["skills"] == RECORD["skills"]
    assert directory.search({"name": "chair", "version": "2"}) == []
    assert directory.search({"skill": "a/b", "domain": "c/d"})[0]["id"] == cid
    assert len(directory.search({})) == 1


def test_a_glob_matches_and_a_plain_value_is_exact():
    directory = make()
    directory.publish(RECORD)
    directory.publish({**RECORD, "name": "chairman"})
    assert len(directory.search({"name": "chair*"})) == 2
    assert len(directory.search({"name": "chair"})) == 1
    assert directory.search({"name": "cha"}) == []


def test_search_is_cut_at_the_limit():
    directory = make(params={"limit": 2})
    for n in range(3):
        directory.publish({**RECORD, "version": str(n)})
    assert len(directory.search({"name": "chair"})) == 2


@pytest.mark.parametrize("query", [{"colour": "red"}, {"name": ""}, {"name": 3}, "name"])
def test_a_bad_query_is_refused_before_any_call(query):
    seen = []
    with pytest.raises(DirectoryError, match="directory search"):
        make(seen=seen).search(query)
    assert seen == []


def test_withdraw_removes_the_record_and_twice_is_not_an_error():
    memory = MemoryBackend()
    directory = make(memory)
    cid = directory.publish(RECORD)
    directory.withdraw(cid)
    directory.withdraw(cid)
    assert memory.records == {}
    with pytest.raises(DirectoryError, match="not a record id"):
        directory.withdraw("--output")


def test_the_client_is_built_on_first_use_with_the_defaults_and_the_revealed_token():
    revealed, seen = [], []

    def reveal(ref):
        revealed.append(ref.name)
        return TOKEN

    directory = make(
        params={"auth_mode": "oidc", "auth_token": SecretRef(name="dir-token"), "timeout_s": 5},
        reveal=reveal,
        seen=seen,
    )
    assert revealed == [] and seen == []  # building reveals and connects nothing
    directory.search({})
    directory.search({})
    (settings, timeout), *rest = seen
    assert rest == [] and timeout == 5 and revealed == ["dir-token"]
    assert settings["auth_token"] == TOKEN and settings["auth_mode"] == "oidc"
    assert settings["server_address"] == "127.0.0.1:8888" and settings["tls_skip_verify"] is False
    assert settings["spiffe_svid_timeout"] == 30.0


def test_defaults_are_documented_in_the_schema_for_every_setting():
    props = AgntcyDir.PARAMS_SCHEMA["properties"]
    assert {k for k, v in props.items() if "default" not in v} == {"auth_token"}
    assert agntcy_dir.DEFAULTS["timeout_s"] == 30 and agntcy_dir.DEFAULTS["limit"] == 100


@pytest.mark.parametrize(
    "params",
    [
        {"auth_token": TOKEN},  # not a reference
        {"auth_mode": "oidc"},  # needs a token
        {"auth_mode": "tls", "tls_ca_file": "x"},  # needs the cert and key
        {"auth_mode": "jwt", "spiffe_socket_path": "x"},  # needs an audience
        {"auth_mode": "x509"},
        {"auth_mode": "basic"},
        {"server": "x"},
        {"timeout_s": 0},
        {"limit": 0},
    ],
)
def test_params_that_do_not_fit_are_refused_without_their_value(params):
    with pytest.raises(DirectoryError, match="params") as info:
        AgntcyDir(params, lambda ref: "")
    assert TOKEN not in str(info.value)


def test_a_failing_call_is_an_error_with_the_status_and_not_the_directory_text():
    for name, text in (("UNAVAILABLE", "unavailable"), ("PERMISSION_DENIED", "permission denied")):
        directory = AgntcyDir({}, lambda r: "", client_factory=lambda s, t, n=name: Failing(GrpcError(n)))
        for call in (lambda d: d.search({}), lambda d: d.publish(RECORD), lambda d: d.withdraw("baeare" + "0" * 40)):
            with pytest.raises(DirectoryError) as info:
                call(directory)
            assert str(info.value).endswith(text) and TOKEN not in str(info.value)


def test_a_deadline_and_a_plain_failure_are_told_apart():
    for exc, text in ((GrpcError("DEADLINE_EXCEEDED"), "timed out"), (ValueError(TOKEN), "failed")):
        directory = AgntcyDir({}, lambda r: "", client_factory=lambda s, t, e=exc: Failing(e))
        with pytest.raises(DirectoryError, match=text) as info:
            directory.publish(RECORD)
        assert TOKEN not in str(info.value)


def test_a_client_that_cannot_be_built_is_an_error_without_its_text():
    def boom(settings, timeout):
        raise ValueError(TOKEN)

    with pytest.raises(DirectoryError, match="could not be built") as info:
        AgntcyDir({}, lambda r: "", client_factory=boom).search({})
    assert TOKEN not in str(info.value)


def test_a_missing_sdk_is_a_clear_refusal(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_sdk(name, *a, **k):
        if name.startswith("agntcy"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_sdk)
    with pytest.raises(DirectoryError, match=r"not installed \(pip install 'mas-lab-library-ioa\[directory\]'\)"):
        AgntcyDir({}, lambda r: "").search({})


def test_a_publish_that_returns_no_id_is_refused():
    class NoId(MemoryBackend):
        def push(self, record):
            return "two words"

    with pytest.raises(DirectoryError, match="no id"):
        make(NoId()).publish(RECORD)


def test_a_search_that_pulls_fewer_records_than_it_listed_is_refused():
    class Short(MemoryBackend):
        def pull(self, cids):
            return []

    memory = Short()
    memory.push(RECORD)
    with pytest.raises(DirectoryError, match="fewer records"):
        make(memory).search({})


def test_the_a2a_url_and_card_come_from_the_module_or_the_locator():
    module = {"name": "integration/a2a", "data": {"card_data": CARD}}
    assert agent_record("c", {**RECORD, "modules": [module]})["a2a"] == {"card": CARD, "url": CARD["url"]}
    only_locator = agent_record("c", {**RECORD, "locators": [{"type": "url", "urls": ["http://x"]}]})
    assert only_locator["a2a"] == {"url": "http://x"}
    assert "a2a" not in agent_record("c", RECORD) and agent_record("c", {"name": "n"})["authors"] == []


def test_the_plugin_is_registered_and_the_stand_in_works():
    assert directory_class("agntcy-dir") is AgntcyDir
    assert isinstance(open_directory("agntcy-dir", {}, lambda ref: ""), AgntcyDir)
    with pytest.raises(DirectoryError, match="not installed"):
        open_directory("no-such-directory", {}, lambda ref: "")
    stand = AgntcyDir.kit_stand_in()
    cid = stand.publish(RECORD)
    assert [r["id"] for r in stand.search({"name": "chair"})] == [cid]


class Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


@pytest.fixture
def fake_sdk(monkeypatch):
    """Stand-ins for the ``agntcy-dir`` modules (the real message types are checked in test_agntcy_dir_sdk.py)."""
    import sys
    import types

    from google.protobuf import json_format, struct_pb2

    built = {}
    cid = "baeare" + "1" * 40
    stored = Msg(data=json_format.ParseDict({**RECORD, "skills": [{"name": "a/b", "id": 7}]}, struct_pb2.Struct()))

    def stub(answer):
        calls = []

        def call(request, timeout=None):
            calls.append((list(request) if hasattr(request, "__next__") else request, timeout))
            return iter(answer)

        call.calls = calls
        return call

    class Rpc(Exception):
        def code(self):
            return Msg(name="NOT_FOUND")

    def gone(request, timeout=None):
        raise Rpc

    class Client:
        def __init__(self, config):
            built["config"] = config
            self.search_client = Msg(SearchCIDs=stub([Msg(record_cid=cid)]))
            self.store_client = Msg(Push=stub([Msg(cid=cid)]), Pull=stub([stored]), Delete=stub([]))
            built["client"] = self

    search = types.SimpleNamespace(
        SearchCIDsRequest=Msg, RecordQuery=Msg, **{f"RECORD_QUERY_TYPE_{n}": n for n in ("NAME", "VERSION", "AUTHOR")}
    )
    search.RECORD_QUERY_TYPE_SKILL_NAME, search.RECORD_QUERY_TYPE_DOMAIN_NAME = "SKILL_NAME", "DOMAIN_NAME"
    models = types.SimpleNamespace(core_v1=types.SimpleNamespace(Record=Msg, RecordRef=Msg), search_v1=search)
    sdk = types.ModuleType("agntcy.dir_sdk")
    sdk.client = types.SimpleNamespace(Client=Client, Config=lambda **kw: Msg(**kw))
    sdk.models = models
    for name, mod in (
        ("agntcy", types.ModuleType("agntcy")),
        ("agntcy.dir_sdk", sdk),
        ("agntcy.dir_sdk.client", sdk.client),
        ("agntcy.dir_sdk.models", models),
    ):
        monkeypatch.setitem(sys.modules, name, mod)
    built["cid"], built["gone"] = cid, gone
    return built


def test_the_default_client_is_built_from_the_params_and_called_with_the_deadline(fake_sdk):
    directory = AgntcyDir({"server_address": "dir:443", "timeout_s": 4, "limit": 9}, lambda ref: "")
    assert "config" not in fake_sdk  # nothing is built before the first call
    assert directory.publish(RECORD) == fake_sdk["cid"]
    config = fake_sdk["config"]
    assert config.server_address == "dir:443" and config.auth_mode == "" and config.tls_skip_verify is False
    store = fake_sdk["client"].store_client
    (([record], timeout),) = store.Push.calls
    assert timeout == 4.0 and record.data.fields["name"].string_value == "chair"
    (found,) = directory.search({"name": "chair", "skill": "a/b", "domain": "c/d", "version": "1", "author": "me"})
    assert found["id"] == fake_sdk["cid"] and found["skills"] == [{"name": "a/b", "id": 7}]
    ((request, timeout),) = fake_sdk["client"].search_client.SearchCIDs.calls
    assert request.limit == 9 and timeout == 4.0
    assert [q.type for q in request.queries] == ["NAME", "SKILL_NAME", "DOMAIN_NAME", "VERSION", "AUTHOR"]
    ((refs, _),) = store.Pull.calls
    assert [r.cid for r in refs] == [fake_sdk["cid"]]


def test_the_default_client_withdraws_and_treats_not_found_as_gone(fake_sdk):
    directory = AgntcyDir({}, lambda ref: "")
    directory.withdraw(fake_sdk["cid"])
    store = fake_sdk["client"].store_client
    ((refs, _),) = store.Delete.calls
    assert [r.cid for r in refs] == [fake_sdk["cid"]]
    store.Delete = fake_sdk["gone"]
    directory.withdraw(fake_sdk["cid"])


def test_the_default_client_refuses_a_delete_that_fails_for_another_reason(fake_sdk):
    directory = AgntcyDir({}, lambda ref: "")
    directory.withdraw(fake_sdk["cid"])

    def down(request, timeout=None):
        raise GrpcError("UNAVAILABLE")

    fake_sdk["client"].store_client.Delete = down
    with pytest.raises(DirectoryError, match="unavailable"):
        directory.withdraw(fake_sdk["cid"])


def test_a_push_that_answers_no_ref_is_refused(fake_sdk):
    directory = AgntcyDir({}, lambda ref: "")
    directory.search({})
    fake_sdk["client"].store_client.Push = lambda request, timeout=None: iter([])
    with pytest.raises(DirectoryError, match="no id"):
        directory.publish(RECORD)
