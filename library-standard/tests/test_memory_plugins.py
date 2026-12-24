#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Agent memories: entries, host (lifetimes, errors, batches), the model's tools and the prompt section."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from mas.library.standard.lib.memory.context import MemoryContext
from mas.library.standard.lib.memory.entries import parse_memory
from mas.library.standard.lib.memory.host import MemoryHost
from mas.library.standard.plugins.system_tools.memory import MemorySystemPlugin
from mas.runtime.contracts.context_contract import ContextRequest
from mas.runtime.system_plugins import CallContext, SessionContext, UnknownSystemToolError


def _spec(tmp_path: Path, **memories: dict[str, Any]) -> dict[str, Any]:
    return {
        "memory": {
            name: {**entry, "binding": {"url": f"sqlite://{tmp_path}/{{agent_id}}-{{name}}.sqlite"}}
            for name, entry in memories.items()
        }
    }


# --- entries -----------------------------------------------------------------------------------------------------


def test_defaults_and_shapes(tmp_path: Path) -> None:
    entries = parse_memory(_spec(tmp_path, facts={"context": True, "tools": {"search": "recall"}}), "a1")
    entry = entries["facts"]
    assert (entry.top_k, entry.section, entry.lifetime) == (3, "Relevant memories (facts)", "session")
    assert entry.tools == {"search": "recall"}
    assert parse_memory({}, "a1") == {}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("semantic", "spec.memory"),
        ({"facts": {"types": []}}, "spec.memory.facts has no setting 'types'"),
        ({"facts": {"context": {"top_k": 0}}}, "spec.memory.facts.context.top_k"),
        ({"facts": {"context": {"top_k": 51}}}, "spec.memory.facts.context.top_k"),
        ({"facts": {"context": {"k": 3}}}, "spec.memory.facts.context has no setting 'k'"),
        ({"facts": {"tools": {"delete": "x"}}}, "has no operation 'delete'"),
        ({"facts": {"tools": {"search": "bad name"}}}, "spec.memory.facts.tools.search"),
        ({"facts": {"lifetime": "forever"}}, "spec.memory.facts.lifetime"),
        ({"Bad Name": {}}, "must be a name"),
        (
            {"a": {"tools": {"search": "same"}}, "b": {"tools": {"search": "same"}}},
            "same",
        ),
    ],
)
def test_a_bad_entry_names_the_field(raw: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_memory({"memory": raw}, "a1")


# --- host --------------------------------------------------------------------------------------------------------


def test_the_session_lifetime_keeps_one_store_and_the_call_lifetime_opens_one_each_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mas.library.standard.lib.memory.host as host_module

    opened: list[object] = []
    real = host_module.open_memory

    def counting(binding: Any) -> Any:
        backend = real(binding)
        opened.append(backend)
        return backend

    monkeypatch.setattr(host_module, "open_memory", counting)
    host = MemoryHost(parse_memory(_spec(tmp_path, kept={"lifetime": "session"}, fresh={"lifetime": "call"}), "a1"))
    for _ in range(3):
        host.write("kept", {"content": "alpha"})
    assert len(opened) == 1
    for _ in range(3):
        host.write("fresh", {"content": "alpha"})
    assert len(opened) == 4
    host.close()


def test_a_fact_written_by_a_call_store_is_read_by_a_later_one(tmp_path: Path) -> None:
    entries = parse_memory(_spec(tmp_path, facts={"lifetime": "call"}), "a1")
    MemoryHost(entries).write("facts", {"content": "Alex likes museums"})
    answer = MemoryHost(entries).read("facts", {"search": "museums"})
    assert "museums" in str(answer["items"])


def test_a_backend_that_raises_is_answered_with_a_status(tmp_path: Path) -> None:
    host = MemoryHost(parse_memory(_spec(tmp_path, facts={}), "a1"))
    host.write("facts", {"content": "x"})  # opens the session store

    def down(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("down")

    host._open["facts"].read_memory = down  # type: ignore[method-assign]
    answer = host.read("facts", {"search": "x"})
    assert answer["status"] == "error" and "down" not in answer["error"]
    host.close()


def test_write_many_writes_every_row_through_the_backend(tmp_path: Path) -> None:
    host = MemoryHost(parse_memory(_spec(tmp_path, facts={}), "a1"))
    answer = host.write_many("facts", [{"key": f"f{i}", "content": f"fact number {i} about trains"} for i in range(5)])
    assert answer["status"] == "ok"
    assert host.read("facts", {"search": "trains", "limit": 10})["count"] == 5
    host.close()


def test_threads_share_a_session_store(tmp_path: Path) -> None:
    host = MemoryHost(parse_memory(_spec(tmp_path, facts={}), "a1"))
    errors: list[object] = []

    def work(n: int) -> None:
        for i in range(10):
            answer = host.write("facts", {"key": f"{n}-{i}", "content": f"thread {n} item {i}"})
            if answer.get("status") == "error":
                errors.append(answer)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    host.close()


# --- the model's tools -------------------------------------------------------------------------------------------


def _plugin(tmp_path: Path, **memories: dict[str, Any]) -> tuple[MemorySystemPlugin, object]:
    plugin = MemorySystemPlugin()
    state = plugin.bind(SessionContext(spec=_spec(tmp_path, **memories), agent_id="a1"))
    return plugin, state


def test_tools_carry_the_given_names_and_the_memory_semantics(tmp_path: Path) -> None:
    plugin, _ = _plugin(
        tmp_path,
        facts={"tools": {"search": "recall", "store": "remember"}},
        notes={"tools": {"search": "notes"}},
        hidden={"context": True},
    )
    by_name = {d.name: d for d in plugin.tools()}
    assert set(by_name) == {"recall", "remember", "notes"}
    assert by_name["recall"].semantics == {"concept": "memory", "op": "read", "subject_arg": "query"}
    assert by_name["remember"].semantics["op"] == "write"
    assert by_name["recall"].is_read_only and not by_name["remember"].is_read_only


def test_two_memories_coexist_and_a_call_goes_to_the_named_one(tmp_path: Path) -> None:
    plugin, state = _plugin(
        tmp_path,
        facts={"tools": {"search": "recall", "store": "remember"}},
        notes={"tools": {"search": "notes", "store": "jot"}},
    )
    ctx = CallContext()
    plugin.call("remember", {"content": "Alex lives in Celestia"}, state=state, context=ctx)
    plugin.call("jot", {"content": "Buy a ticket"}, state=state, context=ctx)
    assert plugin.call("recall", {"query": "Celestia"}, state=state, context=ctx)["count"] == 1
    assert plugin.call("notes", {"query": "Celestia"}, state=state, context=ctx)["count"] == 0
    assert plugin.call("notes", {"query": "ticket"}, state=state, context=ctx)["count"] == 1


def test_forget_deletes_one_fact_by_the_key_a_search_returned(tmp_path: Path) -> None:
    plugin, state = _plugin(
        tmp_path, facts={"tools": {"search": "recall", "store": "remember", "forget": "forget_fact"}}
    )
    ctx = CallContext()
    by_name = {d.name: d for d in plugin.tools()}
    assert by_name["forget_fact"].semantics == {"concept": "memory", "op": "delete", "subject_arg": "key"}
    assert by_name["forget_fact"].is_destructive and not by_name["forget_fact"].is_read_only
    plugin.call("remember", {"content": "Alex lives in Celestia"}, state=state, context=ctx)
    plugin.call("remember", {"content": "Alex likes Verdantia"}, state=state, context=ctx)
    key = plugin.call("recall", {"query": "Celestia"}, state=state, context=ctx)["items"][0]["key"]
    assert plugin.call("forget_fact", {"key": key}, state=state, context=ctx) == {
        "status": "ok",
        "key": key,
        "deleted": True,
    }
    assert plugin.call("recall", {"query": "Celestia"}, state=state, context=ctx)["count"] == 0
    assert plugin.call("recall", {"query": "Verdantia"}, state=state, context=ctx)["count"] == 1
    assert plugin.call("forget_fact", {"key": key}, state=state, context=ctx)["deleted"] is False
    assert plugin.call("forget_fact", {"key": " "}, state=state, context=ctx)["status"] == "error"
    assert plugin.call("forget_fact", {}, state=state, context=ctx)["status"] == "error"


def test_a_memory_whose_backend_cannot_delete_says_so(tmp_path: Path) -> None:
    host = MemoryHost(parse_memory(_spec(tmp_path, facts={}), "a1"))
    host.write("facts", {"key": "k", "content": "x"})  # opens the session store

    def no_delete(memory_type: str, key: str) -> Any:
        raise NotImplementedError

    host._open["facts"].delete_memory = no_delete  # type: ignore[method-assign]
    answer = host.delete("facts", "k")
    assert answer["status"] == "error" and "cannot delete" in answer["error"]
    host.close()


def test_a_call_is_checked(tmp_path: Path) -> None:
    plugin, state = _plugin(tmp_path, facts={"tools": {"search": "recall", "store": "remember"}})
    ctx = CallContext()
    assert plugin.call("recall", {"query": " "}, state=state, context=ctx)["status"] == "error"
    assert plugin.call("recall", {"query": "x", "bogus": 1}, state=state, context=ctx)["status"] == "error"
    assert plugin.call("remember", {"content": ""}, state=state, context=ctx)["status"] == "error"
    with pytest.raises(UnknownSystemToolError):
        plugin.call("other", {}, state=state, context=ctx)


def test_the_tool_schema_is_enforced(tmp_path: Path) -> None:
    plugin, state = _plugin(tmp_path, facts={"tools": {"search": "recall", "store": "remember"}})
    ctx = CallContext()
    for bad in ({"query": "x", "limit": "3"}, {"query": "x", "limit": 0}, {"query": "x", "limit": True}, {"query": 5}):
        assert plugin.call("recall", bad, state=state, context=ctx)["status"] == "error", bad


# --- the prompt section ------------------------------------------------------------------------------------------


def test_context_adds_one_section_per_memory_with_the_turns_query(tmp_path: Path) -> None:
    host = MemoryHost(
        parse_memory(
            _spec(
                tmp_path, facts={"context": {"top_k": 2, "section": "What I know"}}, quiet={"tools": {"search": "q"}}
            ),
            "a1",
        )
    )
    host.write_many("facts", [{"key": f"f{i}", "content": f"Alex visited Paris trip {i}"} for i in range(5)])
    context = MemoryContext(host)
    assert context.collect_context() == []
    assert context.collect_context(ContextRequest(query="nothing matches this xyzzy")) == []
    parts = context.collect_context(ContextRequest(query="Paris"))
    assert [p.section_id for p in parts] == ["memory/facts"]
    assert parts[0].content.startswith("What I know\n") and parts[0].content.count("\n- ") == 2
    host.close()


def test_a_collection_passes_keyword_arguments_to_each_collector() -> None:
    from mas.library.standard.lib.context.plugin_collection import PluginCollection
    from mas.runtime.contracts.context_contract import ContextContract

    seen: list[str] = []

    class Probe(ContextContract):
        plugin_id = "probe@v1"

        def collect_context(self, request: Any = None) -> list[Any]:
            seen.append(request.query)
            return []

    collection = PluginCollection()
    collection.register(Probe())
    collection.collect_results("collect_context", request=ContextRequest(query="hello"))
    assert seen == ["hello"]


def test_a_batch_answer_that_is_not_a_status_is_still_a_status() -> None:
    from mas.library.standard.lib.memory.entries import parse_memory
    from mas.library.standard.lib.memory.host import MemoryHost

    class ListBackend:
        def write_many(self, rows):
            return [r["key"] for r in rows]

        def close(self):
            pass

    host = MemoryHost(parse_memory({"memory": {"f": {"tools": {"search": "a", "store": "b"}}}}, "ag"))
    host._open["f"] = ListBackend()  # type: ignore[assignment]
    assert host.write_many("f", [{"key": "k", "content": "c"}]) == {"status": "ok", "count": 1}


def test_a_wrong_setting_says_why_and_a_name_has_no_trailing_newline() -> None:
    from mas.library.standard.lib.memory.entries import NAME, TOOL_NAME, parse_memory
    from mas.library.standard.lib.memory.host import MemoryHost

    assert not NAME.fullmatch("facts\n") and not TOOL_NAME.fullmatch("tool\n")
    entries = parse_memory(
        {"memory": {"f": {"binding": {"url": "sqlite:", "params": {"max_resultz": 3}}, "tools": {"search": "a"}}}}, "ag"
    )
    answer = MemoryHost(entries).read("f", {"query": "x"})
    assert answer["status"] == "error" and "max_resultz" in answer["error"]


def test_a_sqlite_row_cannot_name_its_file_twice() -> None:
    from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
    from mas.runtime.contracts.memory_contract import MemoryBinding

    with pytest.raises(ValueError, match="db_path"):
        SemanticMemoryPlugin.from_binding(MemoryBinding(name="f", agent_id="a", url="sqlite:", params={"db_path": "z"}))


def test_the_default_store_is_private_to_the_agent_and_the_memory() -> None:
    from mas.library.standard.plugins.memory.memory_semantic import SemanticMemoryPlugin
    from mas.runtime.contracts.memory_contract import MemoryBinding

    def path(agent: str, name: str) -> str:
        return SemanticMemoryPlugin.from_binding(
            MemoryBinding(name=name, agent_id=agent, url="sqlite:")
        )._resolve_db_path()

    paths = {path("a1", "facts"), path("a2", "facts"), path("a1", "notes"), path("a1", "default")}
    assert len(paths) == 4
