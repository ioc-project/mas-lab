#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Where a memory lives: ``bind.memory`` rows, the compile step, scheme lookup, and seeds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mas.ctl.compile import CompileError, fill_agent_defaults
from mas.ctl.compose.models import ResolvedInfra
from mas.ctl.infra.bind import BindError, bind_flavour
from mas.library.standard.lib.memory.entries import parse_memory
from mas.runtime.contracts.memory_contract import MemoryBinding
from mas.runtime.registry.memory_stores import DEFAULT_URL, memory_schemes, open_memory, scheme_of


def _bind(bind: dict[str, Any], agents: list[str]) -> ResolvedInfra:
    return bind_flavour(ResolvedInfra(), {"bind": bind}, agent_ids=agents)


def _agent(name: str, memory: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "Agent", "metadata": {"name": name}, "spec": {"memory": memory}}


# --- bind.memory -------------------------------------------------------------------------------------------------


def test_a_string_and_a_row_are_both_addresses() -> None:
    resolved = _bind(
        {"memory": {"facts": "sqlite:///data/{agent_id}.db", "notes": {"url": "acme://host/space", "top": 3}}},
        ["a1"],
    )
    rows = resolved.agent_memory["a1"]
    assert rows["facts"]["url"] == "sqlite:///data/{agent_id}.db"
    assert rows["notes"]["url"] == "acme://host/space" and rows["notes"]["params"] == {"top": 3}


def test_an_agent_row_wins_over_the_default() -> None:
    resolved = _bind(
        {"memory": {"facts": "sqlite:///a.db"}, "agents": {"a2": {"memory": {"facts": "sqlite:///b.db"}}}},
        ["a1", "a2"],
    )
    assert resolved.agent_memory["a1"]["facts"]["url"] == "sqlite:///a.db"
    assert resolved.agent_memory["a2"]["facts"]["url"] == "sqlite:///b.db"


@pytest.mark.parametrize(
    "row",
    ["no-scheme", "http://user:pw@host/x", {"url": ""}, {"url": "sqlite:", "secret": "plain-text"}, 7],
)
def test_a_bad_row_is_refused(row: Any) -> None:
    with pytest.raises(BindError):
        _bind({"memory": {"facts": row}}, ["a1"])


# --- compile -----------------------------------------------------------------------------------------------------


def test_compile_writes_the_binding_and_implies_the_plugin() -> None:
    infra = _bind({"memory": {"facts": "sqlite:///data/{agent_id}.db"}}, ["a1"])
    spec = fill_agent_defaults(
        _agent("a1", {"facts": {"tools": {"search": "recall"}}, "notes": {"context": True}}), resolved_infra=infra
    )["spec"]
    assert spec["memory"]["facts"]["binding"]["url"] == "sqlite:///data/{agent_id}.db"
    assert spec["memory"]["notes"]["binding"] == {"url": DEFAULT_URL}
    assert "memory" in spec["system_plugins"]


def test_a_memory_without_tools_loads_no_plugin() -> None:
    spec = fill_agent_defaults(_agent("a1", {"facts": {"context": True}}))["spec"]
    assert "memory" not in (spec.get("system_plugins") or [])


def test_compile_refuses_a_bad_entry_and_a_hand_written_binding() -> None:
    with pytest.raises(CompileError, match="spec.memory.facts has no setting 'types'"):
        fill_agent_defaults(_agent("a1", {"facts": {"types": []}}))
    with pytest.raises(CompileError, match="binding"):
        fill_agent_defaults(_agent("a1", {"facts": {"binding": "x"}}))


# --- schemes -----------------------------------------------------------------------------------------------------


def test_the_served_schemes_are_the_registered_rows() -> None:
    assert memory_schemes()["sqlite"]
    assert scheme_of("acme://h/x") == "acme" and scheme_of("sqlite:") == "sqlite"


def test_open_memory_expands_the_address_and_refuses_an_unknown_scheme(tmp_path: Path) -> None:
    backend = open_memory(
        MemoryBinding(name="facts", agent_id="a1", url=f"sqlite://{tmp_path}/{{agent_id}}-{{name}}.sqlite")
    )
    backend.write_memory("semantic", {"key": "k", "content": "hello world"})
    assert (tmp_path / "a1-facts.sqlite").is_file()
    with pytest.raises(ValueError, match="sqlite"):
        open_memory(MemoryBinding(name="facts", agent_id="a1", url="nosuch://x"))


# --- seeds -------------------------------------------------------------------------------------------------------


def test_seeds_go_into_the_named_memory_through_the_contract(tmp_path: Path) -> None:
    from mas.ctl.adapters.memory_seed import MemorySeed, seed_memories
    from mas.library.standard.lib.memory.host import MemoryHost

    spec = {
        "memory": {
            n: {"binding": {"url": f"sqlite://{tmp_path}/{{agent_id}}-{{name}}.sqlite"}} for n in ("facts", "notes")
        }
    }
    entries = parse_memory(spec, "a1")
    seed_memories(entries, [MemorySeed(key="f1", content="Alex likes trains", into="notes")])
    host = MemoryHost(entries)
    assert host.read("notes", {"search": "trains"})["count"] == 1
    assert host.read("facts", {"search": "trains"})["count"] == 0
    host.close()
    with pytest.raises(ValueError, match="several memories"):
        seed_memories(entries, [MemorySeed(key="f2", content="x")])
    with pytest.raises(ValueError, match="no memory of this agent"):
        seed_memories(entries, [MemorySeed(key="f2", content="x", into="nope")])
    with pytest.raises(ValueError, match="need a memory"):
        seed_memories({}, [MemorySeed(key="f2", content="x")])


# --- a whole agent -----------------------------------------------------------------------------------------------


def test_an_agent_gets_both_uses_and_the_seeds_and_a_new_address_moves_the_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mas.ctl.adapters.memory_seed import MemorySeed
    from mas.ctl.infra.resolve import resolve_infra_refs
    from mas.ctl.session.bootstrap import InstantiationOptions, instantiate_runtime
    from mas.library.standard.lib.memory.context import MemoryContext

    monkeypatch.setenv("OPENAI_API_KEY", "ci-test-unused")
    infra = resolve_infra_refs(["standard:openai"], anchor=tmp_path)

    def start(db: str) -> Any:
        bound = bind_flavour(infra, {"bind": {"memory": {"facts": f"sqlite://{tmp_path}/{db}"}}}, agent_ids=["a1"])
        manifest = fill_agent_defaults(
            {
                "kind": "Agent",
                "metadata": {"name": "a1"},
                "spec": {
                    "models": [{"id": "main", "model": "gpt-4o"}],
                    "memory": {"facts": {"context": True, "tools": {"search": "recall", "store": "remember"}}},
                },
            },
            resolved_infra=bound,
            manifest_dir=tmp_path,
        )
        runtime, _ = instantiate_runtime(
            InstantiationOptions(
                agent_manifest=manifest,
                manifest_dir=tmp_path,
                resolved_infra=bound,
                memory_seeds=[MemorySeed(key="f1", content="Alex likes trains")],
                enable_observability=False,
                enable_governance=False,
            )
        )
        return runtime

    runtime = start("one.sqlite")
    collection = runtime.driver.ctx.plugin_collection
    assert collection.get_plugins_by_type(MemoryContext)
    assert (tmp_path / "one.sqlite").is_file()
    start("two.sqlite")
    assert (tmp_path / "two.sqlite").is_file()


# --- the Memory infra kind ---------------------------------------------------------------------------------------


def test_a_flavour_links_a_memory_to_a_shared_memory_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import mas.runtime.registry.memory_stores as ms
    from mas.ctl.infra.resolve import resolve_infra_refs

    monkeypatch.setattr(ms, "memory_schemes", lambda: {"sqlite": "urn:x", "acme": "urn:y"})

    row = tmp_path / "memory.yaml"
    row.write_text(
        "apiVersion: infra/v1\nkind: Memory\nmetadata: {name: team}\n"
        "spec:\n  url: acme://memory.example.com/spaces/1\n  secret: {secret: acme-key}\n  top_k: 4\n",
        encoding="utf-8",
    )
    infra = resolve_infra_refs([str(row)], anchor=tmp_path)
    from mas.runtime.secrets import SecretRef

    team = infra.memories["team"]
    assert (team["url"], team["secret"], team["params"]) == (
        "acme://memory.example.com/spaces/1",
        SecretRef(name="acme-key"),
        {"top_k": 4},
    )
    bound = bind_flavour(infra, {"bind": {"memory": {"facts": {"row": "team"}}}}, agent_ids=["a1"])
    assert bound.agent_memory["a1"]["facts"]["url"] == "acme://memory.example.com/spaces/1"
    from mas.ctl.compile import dump_yaml

    compiled = fill_agent_defaults(_agent("a1", {"facts": {"context": True}}), resolved_infra=bound)
    assert compiled["spec"]["memory"]["facts"]["binding"]["secret"] == {"secret": "acme-key"}
    assert "acme-key" in dump_yaml(compiled)  # a reference, serializable
    with pytest.raises(BindError, match="no Memory infra row"):
        bind_flavour(infra, {"bind": {"memory": {"facts": {"row": "nope"}}}}, agent_ids=["a1"])
    with pytest.raises(BindError, match="no other setting"):
        bind_flavour(infra, {"bind": {"memory": {"facts": {"row": "team", "url": "sqlite:"}}}}, agent_ids=["a1"])


def test_a_memory_row_with_a_password_in_its_url_is_refused(tmp_path: Path) -> None:
    from mas.ctl.infra.resolve import InfraResolveError, resolve_infra_refs

    row = tmp_path / "memory.yaml"
    row.write_text(
        "apiVersion: infra/v1\nkind: Memory\nmetadata: {name: bad}\nspec:\n  url: acme://user:pw@host/x\n",
        encoding="utf-8",
    )
    with pytest.raises((InfraResolveError, ValueError)):
        resolve_infra_refs([str(row)], anchor=tmp_path)


def test_mas_ctl_compile_shows_the_flavours_memory_bindings(tmp_path: Path) -> None:
    from mas.ctl.compile import compile_manifest

    agent = tmp_path / "agent.yaml"
    agent.write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: a1}\nspec:\n  memory:\n    facts: {context: true}\n",
        encoding="utf-8",
    )
    compiled = compile_manifest(
        agent, [], flavour_spec={"bind": {"memory": {"facts": "sqlite:///data/{agent_id}.db"}}}, validate=False
    )
    assert compiled.agent["spec"]["memory"]["facts"]["binding"]["url"] == "sqlite:///data/{agent_id}.db"


def test_a_compiled_binding_with_a_plugin_name_passes_the_agent_schema(tmp_path: Path) -> None:
    """The compiled spec is validated; a `plugin` in its binding must be a property the schema knows."""
    from mas.ctl.compile import compile_manifest

    agent = tmp_path / "agent.yaml"
    agent.write_text(
        "apiVersion: mas/v1\nkind: Agent\nmetadata: {name: a1}\n"
        "spec:\n  description: d\n  memory:\n    facts: {context: true}\n",
        encoding="utf-8",
    )
    compiled = compile_manifest(
        agent, [], flavour_spec={"bind": {"memory": {"facts": {"plugin": "semantic"}}}}, validate=True
    )
    assert compiled.agent["spec"]["memory"]["facts"]["binding"]["plugin"] == "semantic"


def test_seeds_without_a_key_stay_distinct() -> None:
    from mas.ctl.adapters.memory_seed import MemorySeedLoader

    seeds = MemorySeedLoader.load_data([{"content": "one", "source": "s"}, {"content": "two", "source": "s"}])
    assert len({s.key for s in seeds}) == 2


def test_two_plugins_on_one_scheme_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    import mas.runtime.registry.memory_stores as ms

    def entry(urn: str) -> types.SimpleNamespace:
        return types.SimpleNamespace(urn=urn, attributes={"url_schemes": {"dup": "http"}})

    registry = types.SimpleNamespace(get_by_category=lambda _c: [entry("urn:a"), entry("urn:b")])
    monkeypatch.setattr(ms, "get_registry", lambda: registry)
    with pytest.raises(ValueError, match="both serve"):
        ms.memory_schemes()


def test_a_seed_without_content_is_refused() -> None:
    from mas.ctl.adapters.memory_seed import MemorySeedLoader

    with pytest.raises(ValueError, match="content"):
        MemorySeedLoader.load_data([{"contents": "typo"}])
    assert MemorySeedLoader.load_data([{"content": 0, "key": "z"}])[0].content == "0"


def test_a_row_cannot_carry_a_credential() -> None:
    from mas.ctl.infra.memory_rows import parse_memory_row

    for bad in ({"url": "acme://h/x", "api_key": "sk-1"}, {"url": "acme://h/x", "secret": {"value": "sk-2"}}):
        with pytest.raises(ValueError):
            parse_memory_row(bad, "bind.memory.f")
    for nested in ({"auth": {"password": "p"}}, {"headers": {"Authorization": "Bearer sk"}}):
        with pytest.raises(ValueError):
            parse_memory_row({"url": "acme://h/x", **nested}, "f")
    for nested in (
        {"servers": [{"password": "p"}]},
        {"headers": [{"Authorization": "Bearer x"}]},
        {"auth": {"token": {"value": "s"}}},
    ):
        with pytest.raises(ValueError):
            parse_memory_row({"url": "acme://h/x", **nested}, "f")
    parse_memory_row({"url": "acme://h/x", "headers": {"Accept": "application/json"}, "max_tokens": 5}, "f")
    ok = parse_memory_row({"url": "acme://h/x", "secret": {"secret": "k"}, "api_key": {"secret": "k2"}}, "f")
    assert ok["secret"] == {"secret": "k"}
    assert "sk-" not in repr(MemoryBinding(name="f", agent_id="a", secret="sk-1", params={"x": "sk-1"}))


def test_an_unserved_scheme_fails_at_compile() -> None:
    doc = {"kind": "Agent", "metadata": {"name": "ag"}, "spec": {"memory": {"facts": {"context": True}}}}
    infra = ResolvedInfra(agent_memory={"ag": {"facts": {"url": "nobody://x/y", "params": {}}}})
    with pytest.raises(CompileError, match="nobody"):
        fill_agent_defaults(doc, resolved_infra=infra)


def test_a_name_an_agents_own_row_gives_must_be_a_memory_it_has() -> None:
    doc = {"kind": "Agent", "metadata": {"name": "ag"}, "spec": {"memory": {"facts": {"context": True}}}}
    own = ResolvedInfra(
        agent_memory={"ag": {"factz": {"url": "sqlite:", "params": {}}}}, agent_memory_own={"ag": ("factz",)}
    )
    with pytest.raises(CompileError, match="factz"):
        fill_agent_defaults(doc, resolved_infra=own)
    # a shared row for a memory this agent does not have is fine (a baseline arm), and so is a memory an overlay added
    shared = ResolvedInfra(agent_memory={"ag": {"other": {"url": "sqlite:", "params": {}}}})
    fill_agent_defaults(doc, resolved_infra=shared)


def test_own_rows_are_listed_by_the_flavour_binding() -> None:
    from mas.ctl.compile import _with_memory_bindings

    flavour = {"bind": {"memory": {"facts": "sqlite:"}, "agents": {"ag": {"memory": {"notes": "sqlite:"}}}}}
    infra = _with_memory_bindings(ResolvedInfra(), flavour, ["ag", "other"])
    assert infra.agent_memory_own == {"ag": ("notes",)}


# --- a row that names its plugin ---------------------------------------------------------------------------------


def test_a_row_may_name_its_plugin_and_then_needs_no_address() -> None:
    resolved = _bind({"memory": {"facts": {"plugin": "semantic", "max_results": 3}}}, ["a1"])
    assert resolved.agent_memory["a1"]["facts"] == {"plugin": "semantic", "params": {"max_results": 3}}
    both = _bind({"memory": {"facts": {"plugin": "mas.mem.semantic", "url": "sqlite:///a.db"}}}, ["a1"])
    assert both.agent_memory["a1"]["facts"] == {"plugin": "mas.mem.semantic", "url": "sqlite:///a.db", "params": {}}


@pytest.mark.parametrize("row", [{"max_results": 3}, {"plugin": ""}, {"plugin": 7}, {"plugin": "x", "url": ""}])
def test_a_row_needs_a_url_or_a_plugin_and_both_must_be_strings(row: Any) -> None:
    with pytest.raises(BindError):
        _bind({"memory": {"facts": row}}, ["a1"])


@pytest.mark.parametrize("plugin", ["semantic", "mas.mem.semantic", "SEMANTIC"])
def test_the_plugin_is_found_by_name_or_urn_and_opens(plugin: str, tmp_path: Path) -> None:
    backend = open_memory(
        MemoryBinding(name="facts", agent_id="a1", plugin=plugin, url=f"sqlite://{tmp_path}/x.sqlite")
    )
    backend.write_memory("semantic", {"key": "k", "content": "hello world"})
    assert (tmp_path / "x.sqlite").is_file()


def test_a_named_plugin_that_needs_no_address_gets_its_default() -> None:
    from mas.runtime.registry.memory_stores import plugin_for

    assert plugin_for(MemoryBinding(name="facts", agent_id="a1", plugin="semantic")) == "mas.mem.semantic"
    assert plugin_for(MemoryBinding(name="facts", agent_id="a1")) == "mas.mem.semantic"  # no row: sqlite:


def test_the_plugin_name_wins_over_the_scheme() -> None:
    """The scheme chooses nothing when a plugin is named: an address no plugin serves reaches the named one."""
    from mas.runtime.registry.memory_stores import plugin_for

    binding = MemoryBinding(name="facts", agent_id="a1", plugin="semantic", url="nobody://x")
    assert plugin_for(binding) == "mas.mem.semantic"


def test_an_unknown_or_ambiguous_plugin_name_says_what_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    from mas.runtime.registry import get_registry
    from mas.runtime.registry.memory_stores import plugin_for

    with pytest.raises(ValueError, match=r"no installed memory plugin is named 'nosuch'.*mas\.mem\.semantic"):
        plugin_for(MemoryBinding(name="facts", agent_id="a1", plugin="nosuch"))
    registry = get_registry()
    entry = registry.get_entry("mas.mem.semantic")
    other = type(entry)(urn="mas.mem.other", shortcuts=["semantic"])
    monkeypatch.setattr(registry, "entries_named", lambda name, types=None: [entry, other])
    with pytest.raises(ValueError, match=r"ambiguous.*mas\.mem\.other, mas\.mem\.semantic"):
        plugin_for(MemoryBinding(name="facts", agent_id="a1", plugin="semantic"))


def test_compile_checks_the_named_plugin() -> None:
    doc = {"kind": "Agent", "metadata": {"name": "ag"}, "spec": {"memory": {"facts": {"context": True}}}}
    bad = ResolvedInfra(agent_memory={"ag": {"facts": {"plugin": "nosuch", "params": {}}}})
    with pytest.raises(CompileError, match="nosuch"):
        fill_agent_defaults(doc, resolved_infra=bad)
    good = ResolvedInfra(agent_memory={"ag": {"facts": {"plugin": "semantic", "params": {}}}})
    binding = fill_agent_defaults(doc, resolved_infra=good)["spec"]["memory"]["facts"]["binding"]
    assert binding["plugin"] == "semantic" and "url" not in binding
