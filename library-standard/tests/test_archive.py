#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Conversation archive: covering views, nested summaries, disk spill."""

from __future__ import annotations

from pathlib import Path

from mas.library.standard.lib.context.archive import ConversationChunkStore, inspect_tree
from mas.library.standard.lib.context.archive.persist import spill_cold_payloads
from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
from mas.library.standard.plugins.context.host import AutoCtxAssembler
from mas.runtime.contracts.chunk_meta import attach_chunk_meta
from mas.runtime.contracts.context_assembly import assemble_llm_messages


def _turn(user: str, assistant: str) -> list[dict]:
    return [
        {"role": "user", "content": user},
        {"role": "assistant", "content": assistant},
    ]


def test_fold_keeps_children_and_covers_archive() -> None:
    store = ConversationChunkStore()
    ids = [store.append_turn(_turn(f"q{i}", f"a{i}")) for i in range(4)]
    store.fold(ids[:2], "older")
    assert store.covers_archive()
    projected = store.project_messages()
    assert projected[0]["content"].endswith("older")
    users = [m["content"] for m in projected if m.get("role") == "user"]
    assert users == ["q2", "q3"]
    tree = inspect_tree(store)
    covered = [leaf["chunk_id"] for leaf in tree["leaves"] if leaf["covered_by_summary"]]
    assert set(covered) == set(ids[:2])


def test_nested_fold_still_covers_every_leaf() -> None:
    store = ConversationChunkStore()
    ids = [store.append_turn(_turn(f"q{i}", f"a{i}")) for i in range(6)]
    store.fold(ids[:2], "s1")
    prefix = list(store.order[:2])
    store.fold(prefix, "s2")
    assert store.covers_archive()
    users = [m["content"] for m in store.project_messages() if m.get("role") == "user"]
    assert users == ["q3", "q4", "q5"]
    dump = store.to_dict()
    assert "q0" in str(dump)
    assert "s1" in str(dump)


def test_pinned_skill_leaf_stays_in_covering_view() -> None:
    store = ConversationChunkStore()
    skill = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "activate_skill", "arguments": "{}"}}],
        },
        attach_chunk_meta(
            {
                "role": "tool",
                "tool_call_id": "c1",
                "content": '<skill_content name="lockrules">LOCK RULES</skill_content>',
            },
            {
                "pin_policy": "never",
                "semantic": "instruction",
                "section_id": "skills/activated/lockrules",
            },
        ),
    ]
    sid = store.append_turn(skill)
    others = [store.append_turn(_turn(f"q{i}", f"a{i}")) for i in range(3)]
    store.fold([sid, others[0]], "older")
    assert store.covers_archive()
    projected = store.project_messages()
    assert "LOCK RULES" in str(projected)
    assert store.chunks[sid].pin_policy == "never"


def test_spill_cold_leaves_then_project_reloads(tmp_path: Path) -> None:
    store = ConversationChunkStore()
    ids = [store.append_turn(_turn("q" + "x" * 200, "a" + "y" * 200)) for _ in range(3)]
    store.fold(ids[:2], "sum")
    store.configure(
        persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), memory_watermark_bytes=10**9
    )
    spilled = spill_cold_payloads(store, store.object_store, watermark=1)
    assert spilled >= 1
    assert store.chunks[ids[0]].spilled is True
    tree = inspect_tree(store)
    assert "xxx" in str(tree["leaves"])
    assert store.chunks[ids[0]].spilled is True
    assert store.chunks[ids[0]].messages == []
    assert store.project_messages()[0]["content"].endswith("sum")
    assert store.covers_archive()


def test_default_store_does_not_write_disk(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    store = ConversationChunkStore()
    store.append_turn(_turn("hello", "world"))
    assert store.persist_dir == ""
    assert list(tmp_path.rglob("*.json")) == []


async def test_assembled_request_is_chat_messages_not_chunk_ids() -> None:
    ctx = AutoCtxAssembler(injected_context=["You are a helper."])
    ctx.note_user_input("hello")
    await ctx.note_agent_response("hi there")
    messages = await assemble_llm_messages(ctx)
    covering = ctx.conversation_chunks.covering_ids()
    assert covering
    for msg in messages:
        assert "chunk_id" not in msg
        text = str(msg.get("content") or "")
        for cid in covering:
            assert cid not in text
    assert {"role": "user", "content": "hello"} in messages
    assert {"role": "assistant", "content": "hi there"} in messages
    assert ctx.last_context_usage["archive_covering_ids"] == covering


async def test_under_limit_assembly_is_verbatim_committed_plus_wm() -> None:
    """Runs that never hit the window keep the same messages[] as a manual join."""
    ctx = AutoCtxAssembler(injected_context=["You are a helper."])
    ctx.note_user_input("hello")
    await ctx.note_agent_response("hi there")
    ctx.note_user_input("follow-up")
    ctx.record_assistant_tool_call(call_id="c1", tool_name="lookup", arguments={})
    ctx.record_tool_result(call_id="c1", content="ok")
    first = await assemble_llm_messages(ctx)
    second = await assemble_llm_messages(ctx)
    assert first == second
    assert not any(str(m.get("content") or "").startswith("[Conversation summary") for m in first)
    assert first[0] == {"role": "system", "content": "You are a helper."}
    assert {"role": "user", "content": "hello"} in first
    assert {"role": "assistant", "content": "hi there"} in first
    users = [m for m in first if m.get("role") == "user"]
    assert users[-1]["content"] == "follow-up"
    assert first[-1]["role"] == "tool" and first[-1]["content"] == "ok"
    assert ctx.conversation_chunks.covers_archive()
    assert ctx.conversation_chunks.project_messages() == ctx.committed_messages


async def test_live_skill_body_survives_more_than_twenty_tool_rows() -> None:
    ctx = AutoCtxAssembler(last_user_text="run protocol")
    ctx.record_assistant_tool_call(call_id="sk", tool_name="activate_skill", arguments={})
    ctx.record_tool_result(
        call_id="sk",
        content='<skill_content name="lockrules">PINNED BODY</skill_content>',
        chunk={
            "pin_policy": "never",
            "semantic": "instruction",
            "section_id": "skills/activated/lockrules",
        },
    )
    for i in range(24):
        ctx.record_assistant_tool_call(call_id=f"t{i}", tool_name="step", arguments={})
        ctx.record_tool_result(call_id=f"t{i}", content=f"r{i}")
    messages = await assemble_llm_messages(ctx)
    assert "PINNED BODY" in str(messages)
    assert len([m for m in messages if m.get("role") == "tool"]) == 25


def test_configure_archive_store_ignores_spec_params() -> None:
    from mas.library.standard.lib.context.spec import configure_archive_store

    ctx = AutoCtxAssembler(archive_dir="/tmp/from-ctx", archive_watermark_bytes=12)
    store = ctx.conversation_chunks
    configure_archive_store(
        store,
        ctx,
        manifest={
            "spec": {
                "context_manager": {"params": {"archive": {"path": "/tmp/from-spec", "memory_watermark_bytes": 99}}}
            }
        },
    )
    assert store.persist_dir == "/tmp/from-ctx"
    assert store.memory_watermark_bytes == 12


def test_a_store_ref_names_the_object_store_that_keeps_the_archive(tmp_path: Path) -> None:
    from mas.library.standard.lib.context.spec import configure_archive_store
    from mas.library.standard.lib.object_store.filesystem import FilesystemObjectStore
    from mas.library.standard.lib.object_store.memory import MemoryObjectStore

    ref = {"type": "filesystem", "params": {"path": str(tmp_path / "blobs")}}
    ctx = AutoCtxAssembler(store_ref=ref, archive_dir=str(tmp_path / "ignored"))
    configure_archive_store(ctx.conversation_chunks, ctx)
    assert isinstance(ctx.conversation_chunks.object_store, FilesystemObjectStore)
    assert ctx.conversation_chunks.object_store.directory == tmp_path / "blobs"
    ctx.conversation_chunks.append_turn([{"role": "user", "content": "hello"}])
    assert list((tmp_path / "blobs").glob("*.blob"))

    by_name = AutoCtxAssembler(store_ref="standard")
    configure_archive_store(by_name.conversation_chunks, by_name)
    assert isinstance(by_name.conversation_chunks.object_store, MemoryObjectStore)


async def test_assemble_annotates_archive_view_id() -> None:
    ctx = AutoCtxAssembler()
    ctx.note_user_input("hello")
    await ctx.note_agent_response("world")
    await assemble_llm_messages(ctx)
    usage = ctx.last_context_usage or {}
    assert usage["archive_view_id"] == ctx.conversation_chunks.view_id
    assert ctx.conversation_chunks.order[0] in usage["archive_covering_ids"]
    assert usage["system_prefix_hash"] == "" or isinstance(usage["system_prefix_hash"], str)
    await assemble_llm_messages(ctx)
    assert ctx.last_context_usage["system_prefix_reused"] is True or ctx.last_context_usage["system_prefix_hash"] == ""


def test_unsafe_chunk_id_cannot_escape_the_store(tmp_path: Path) -> None:
    from mas.library.standard.lib.context.archive.chunks import MessageChunk

    archive = tmp_path / "archive"
    store = ConversationChunkStore()
    store.configure(persist_dir=str(archive), object_store=FilesystemObjectStore(archive))
    chunk = MessageChunk(chunk_id="../outside/escaped", messages=[{"role": "user", "content": "x"}])
    store.chunks[chunk.chunk_id] = chunk
    store.order.append(chunk.chunk_id)
    store.persist_all()
    assert sorted(p.relative_to(tmp_path).parts[0] for p in tmp_path.rglob("*") if p.is_file()) == ["archive"]


def test_persist_dir_writes_every_leaf_not_only_overflow(tmp_path: Path) -> None:
    store = ConversationChunkStore()
    store.configure(
        persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), memory_watermark_bytes=10**9
    )
    cid = store.append_turn(_turn("hello", "world"))
    key = store.payload_keys[cid]
    assert "hello" in FilesystemObjectStore(tmp_path).get(key).decode()
    assert store.chunks[cid].messages  # still hot in RAM


def test_shallow_checkpoint_omits_payloads_deep_hydrates(tmp_path: Path) -> None:
    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), memory_watermark_bytes=1)
    ids = [store.append_turn(_turn("q" + "x" * 80, "a" + "y" * 80)) for _ in range(3)]
    store.fold(ids[:2], "sum")
    shallow = store.checkpoint_payload("shallow")
    deep = store.checkpoint_payload("deep")
    assert shallow["persist_dir"] == str(tmp_path)
    leaf = next(c for c in shallow["chunks"].values() if c.get("kind") != "summary")
    assert leaf["messages"] == []
    hydrated = next(c for c in deep["chunks"].values() if c.get("kind") != "summary")
    assert hydrated["messages"]
    restored = ConversationChunkStore.from_dict(shallow)
    assert restored.project_messages()[0]["content"].endswith("sum")


def test_shallow_without_persist_dir_falls_back_to_deep() -> None:
    store = ConversationChunkStore()
    store.append_turn(_turn("keep", "me"))
    payload = store.checkpoint_payload("reference")
    leaf = next(iter(payload["chunks"].values()))
    assert leaf["messages"][0]["content"] == "keep"


def test_archive_cap_keeps_what_does_not_fit_in_memory(tmp_path: Path, caplog) -> None:
    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path / "a"), object_store=FilesystemObjectStore(tmp_path / "a"), max_bytes=1500)
    ids = [store.append_turn(_turn(f"q{i}" + "x" * 100, "a")) for i in range(20)]
    on_disk = set(store.payload_keys)
    assert 0 < len(on_disk) < 20
    assert FilesystemObjectStore(tmp_path / "a").used() <= 1500
    assert on_disk == set(ids[: len(on_disk)])
    assert all(store.chunks[i].messages for i in ids[len(on_disk) :])
    assert sum("max_bytes" in r.message for r in caplog.records) <= 1


def test_a_chunk_is_put_once_and_a_full_store_refuses_the_next(tmp_path: Path) -> None:
    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), max_bytes=2000)
    cid = store.append_turn(_turn("q" * 400, "a"))
    held = store.object_store.list()
    store.persist_all()
    assert store.object_store.list() == held and list(store.payload_keys) == [cid]
    small = ConversationChunkStore()
    small.configure(
        persist_dir=str(tmp_path / "other"), object_store=FilesystemObjectStore(tmp_path / "other"), max_bytes=10
    )
    small.append_turn(_turn("q" * 400, "a"))
    assert small.payload_keys == {} and small.object_store.list() == []


def test_archive_cap_round_trips_and_is_checked(tmp_path: Path) -> None:
    import pytest

    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path), object_store=FilesystemObjectStore(tmp_path), max_bytes=4096)
    assert ConversationChunkStore.from_dict(store.to_dict()).max_bytes == 4096
    for bad in (0, True):
        with pytest.raises(ValueError):
            ConversationChunkStore().configure(max_bytes=bad)


def test_every_chunk_refused_by_the_cap_leaves_one_event(tmp_path: Path) -> None:
    store = ConversationChunkStore()
    store.configure(persist_dir=str(tmp_path / "a"), object_store=FilesystemObjectStore(tmp_path / "a"), max_bytes=1500)
    ids = [store.append_turn(_turn(f"q{i}" + "x" * 100, "a")) for i in range(20)]
    on_disk = set(store.payload_keys)
    events = store.pop_limit_events()
    assert {e["chunk_id"] for e in events} == set(ids) - on_disk
    assert all(
        e["limit"] == "archive_max_bytes" and e["limit_value"] == 1500 and e["action"] == "kept_in_memory"
        for e in events
    )
    assert all(e["bytes_on_disk"] <= 1500 and e["chunk_bytes"] > 0 for e in events)
    store.configure(
        persist_dir=str(tmp_path / "a"), object_store=FilesystemObjectStore(tmp_path / "a"), max_bytes=1500
    )  # a retry of the same chunks
    assert store.pop_limit_events() == [] and store.pop_limit_events() == []


def test_archive_on_overflow_error_raises_naming_the_cap(tmp_path: Path) -> None:
    import pytest
    from mas.runtime.contracts.context_host import ArchiveFull

    store = ConversationChunkStore()
    store.configure(
        persist_dir=str(tmp_path / "a"),
        object_store=FilesystemObjectStore(tmp_path / "a"),
        max_bytes=1500,
        on_overflow="error",
    )
    with pytest.raises(ArchiveFull, match="1500"):
        for i in range(20):
            store.append_turn(_turn(f"q{i}" + "x" * 100, "a"))
    assert store.pop_limit_events() == []


def test_archive_on_overflow_is_checked_and_round_trips() -> None:
    import pytest

    with pytest.raises(ValueError, match="on_overflow"):
        ConversationChunkStore().configure(on_overflow="ignore")
    store = ConversationChunkStore()
    store.configure(on_overflow="error")
    assert ConversationChunkStore.from_dict(store.to_dict()).on_overflow == "error"
    assert ConversationChunkStore().on_overflow == "trim"
