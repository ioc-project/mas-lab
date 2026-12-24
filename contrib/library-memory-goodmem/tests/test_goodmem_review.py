#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Boundaries of the GoodMem backend found in review: shared spaces, failed rewrites, seeds, addresses."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from mas.library.memory_goodmem import goodmem
from mas.library.standard.lib.memory.entries import parse_memory
from mas.library.standard.lib.memory.host import MemoryHost
from mas.runtime.contracts.memory_contract import MemoryBinding
from mas.runtime.secrets import SecretResolver, set_process_resolver
from secret_fakes import MemorySecretStore
from test_memory_kit import SERVICES, FakeGoodMem, _services, make_backend  # noqa: F401


def _provider(space: str, url: str, agent: str, name: str = "facts") -> goodmem.GoodMemMemoryProvider:
    return goodmem.GoodMemMemoryProvider(
        url=url, space_id=space, api_key={"secret": "goodmem"}, agent_id=agent, name=name
    )


def _shared_space(fake: FakeGoodMem | None = None) -> tuple[str, str]:
    space = str(uuid4())
    url = f"https://{space}.goodmem.example"
    SERVICES[url] = httpx.MockTransport(fake or FakeGoodMem(space))
    set_process_resolver(SecretResolver(MemorySecretStore({"goodmem": {"value": "k"}})))
    return space, url


def test_seeds_go_through_the_host_and_the_seed_adapter() -> None:
    backend = make_backend()
    host = MemoryHost(parse_memory({"memory": {"f": {"tools": {"search": "a"}}}}, "ag"))
    host._open["f"] = backend  # type: ignore[assignment]
    assert host.write_many("f", [{"key": "f1", "content": "Alex likes trains"}]) == {"status": "ok", "count": 1}


def test_two_agents_in_one_space_do_not_overwrite_or_read_each_other() -> None:
    space, url = _shared_space()
    a, b = _provider(space, url, "alice"), _provider(space, url, "bob")
    a.write_many([{"key": "g1", "content": "alice fact about trains"}])
    b.write_many([{"key": "g1", "content": "bob fact about trains"}])  # the same key, no "already exists"
    b.write_memory("semantic", {"key": "g1", "content": "bob rewrote trains"})
    got_a = a.read_memory("semantic", {"search": "trains"})
    assert [i["content"] for i in got_a["items"]] == ["alice fact about trains"]
    got_b = b.read_memory("semantic", {"search": "trains"})
    assert [i["content"] for i in got_b["items"]] == ["bob rewrote trains"]


def test_a_failed_rewrite_puts_the_old_fact_back() -> None:
    fake = FakeGoodMem("")
    space, url = _shared_space(fake)
    fake.space = space
    p = _provider(space, url, "ag")
    p.write_memory("semantic", {"key": "a", "content": "one"})
    state = {"deleted": False, "failed": False}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            state["deleted"] = True
        elif state["deleted"] and not state["failed"] and request.method == "POST":
            state["failed"] = True  # the create of the new content, right after the old one was deleted
            return httpx.Response(400, json={"error": "refused"})
        return fake(request)

    SERVICES[url] = httpx.MockTransport(flaky)
    with pytest.raises(Exception):  # noqa: B017, PT011
        p.write_memory("semantic", {"key": "a", "content": "two"})
    assert state["failed"]
    assert [i["content"] for i in p.read_memory("semantic", {"search": "one"})["items"]] == ["one"]


def test_other_agents_chunks_do_not_starve_a_read_or_break_has_more() -> None:
    space, url = _shared_space()
    alice, bob = _provider(space, url, "alice"), _provider(space, url, "bob")
    for n in range(3):
        bob.write_memory("semantic", {"key": f"b{n}", "content": f"trains bob {n}"})
    for n in range(3):
        alice.write_memory("semantic", {"key": f"a{n}", "content": f"trains alice {n}"})
    got = alice.read_memory("semantic", {"search": "trains", "limit": 2})
    assert got["count"] == 2 and got["has_more"] is True
    whole = alice.read_memory("semantic", {"search": "trains", "limit": 3})
    assert whole["count"] == 3 and whole["has_more"] is False


def test_a_version_written_by_something_else_does_not_crash_a_replay() -> None:
    fake = FakeGoodMem("")
    space, url = _shared_space(fake)
    fake.space = space
    p = _provider(space, url, "ag")
    p.write_memory("semantic", {"key": "a", "content": "one"})
    for m in fake.memories.values():
        m["metadata"]["mas_version"] = "2"
    p.write_memory("semantic", {"key": "a", "content": "two"})


def test_agent_and_name_cannot_be_split_differently_into_one_id() -> None:
    space = str(uuid4())
    a = goodmem.GoodMemMemoryProvider(
        url="http://h", space_id=space, api_key={"secret": "k"}, agent_id="a", name="b\x00c"
    )
    b = goodmem.GoodMemMemoryProvider(
        url="http://h", space_id=space, api_key={"secret": "k"}, agent_id="a\x00b", name="c"
    )
    assert a._memory_id("k") != b._memory_id("k")


def test_a_seed_replayed_after_the_agent_rewrote_it_keeps_the_rewrite() -> None:
    p = make_backend()
    p.write_many([{"key": "a", "content": "one"}])
    p.write_memory("semantic", {"key": "a", "content": "two"})
    assert p.write_many([{"key": "a", "content": "one"}]) == ["a"]
    assert [i["content"] for i in p.read_memory("semantic", {"search": "two"})["items"]] == ["two"]
    with pytest.raises(ValueError, match="different content"):  # a seed that changed before any rewrite is noticed
        p.write_many([{"key": "b", "content": "x"}])
        p.write_many([{"key": "b", "content": "y"}])


def test_the_version_is_kept_by_the_memory_and_a_retry_changes_nothing() -> None:
    p = make_backend()
    with pytest.raises(ValueError, match="mas_version"):
        p.write_memory("semantic", {"key": "m", "content": "c", "metadata": {"mas_version": 7}})
    versions = [p.write_memory("semantic", {"key": "m", "content": "c"})["version"] for _ in range(3)]
    assert versions == [1, 1, 1]


@pytest.mark.parametrize("limit", [None, "3", 3.0])
def test_a_limit_of_another_type_is_read_like_the_sqlite_one(limit) -> None:
    p = make_backend()
    p.write_memory("semantic", {"key": "m", "content": "trains"})
    assert p.read_memory("semantic", {"search": "trains", "limit": limit})["count"] == 1


def test_a_limit_that_is_not_a_number_says_so() -> None:
    with pytest.raises(ValueError, match="limit"):
        make_backend().read_memory("semantic", {"search": "x", "limit": "many"})


@pytest.mark.parametrize(
    "url",
    [
        "goodmem://user:pw@h:1",
        "goodmem://h:1/base/path",
        "goodmem://h:abc",
        "goodmem://h:99999",
        "goodmem://h?x=1",
        "goodmem:",
    ],
)
def test_an_address_with_more_than_a_host_is_refused(url) -> None:
    binding = MemoryBinding(
        name="f", agent_id="a", url=url, secret={"secret": "goodmem"}, params={"space_id": str(uuid4())}
    )
    with pytest.raises(ValueError, match="goodmem://HOST"):
        goodmem.GoodMemMemoryProvider.from_binding(binding)


def test_a_payload_without_content_or_with_a_number_key_is_refused_clearly() -> None:
    p = make_backend()
    with pytest.raises(ValueError, match="content"):
        p.write_memory("semantic", {"key": "k"})
    with pytest.raises(ValueError, match="key"):
        p.write_memory("semantic", {"key": 4, "content": "c"})


def test_a_read_that_could_not_look_at_everything_does_not_say_there_is_nothing_more(monkeypatch) -> None:
    monkeypatch.setattr(goodmem, "_MAX_CHUNKS", 8)
    space, url = _shared_space()
    alice, bob = _provider(space, url, "alice"), _provider(space, url, "bob")
    for n in range(10):
        bob.write_memory("semantic", {"key": f"b{n}", "content": f"trains bob {n}"})
    # the service returns the nearest chunks first: alice's is further from "trains" than every one of bob's
    alice.write_memory("semantic", {"key": "a", "content": "trains alice with a good many other words around it"})
    got = alice.read_memory("semantic", {"search": "trains", "limit": 2})
    assert got["count"] == 0 and got["has_more"] is True


def _rewrite_with_a_replacement_that_never_indexes(
    final_status: str | None,
) -> goodmem.GoodMemMemoryProvider:
    """A provider whose rewrite to "two" creates a memory that reports PENDING, then ``final_status`` (None: stays
    PENDING)."""
    import base64
    import json

    fake = FakeGoodMem("")
    space, url = _shared_space(fake)
    fake.space = space
    p = _provider(space, url, "ag")
    p.write_memory("semantic", {"key": "a", "content": "one"})

    def service(request: httpx.Request) -> httpx.Response:
        response = fake(request)
        path = request.url.path
        if request.method == "POST" and path == "/v1/memories" and b'"two"' in request.content:
            body = json.loads(response.content)
            return httpx.Response(response.status_code, json={**body, "processingStatus": "PENDING"})
        if path == "/v1/memories:batchGet":
            body = json.loads(response.content)
            for result in body["results"]:
                memory = result.get("memory")
                if memory and base64.b64decode(memory["originalContent"]) == b"two":
                    memory["processingStatus"] = final_status or "PENDING"
            return httpx.Response(200, json=body)
        return response

    SERVICES[url] = httpx.MockTransport(service)
    return p


def test_a_replacement_that_fails_to_index_puts_the_old_fact_back() -> None:
    p = _rewrite_with_a_replacement_that_never_indexes("FAILED")
    with pytest.raises(RuntimeError, match="failed to index"):
        p.write_memory("semantic", {"key": "a", "content": "two"})
    items = p.read_memory("semantic", {"search": "one"})["items"]
    assert [i["content"] for i in items] == ["one"]
    found = p.read_memory("semantic", {"search": "two"})["items"]
    assert [i for i in found if i["content"] == "two"] == []  # the failed replacement is gone


def test_a_replacement_that_never_finishes_indexing_puts_the_old_fact_back(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(range(0, 10_000, 40))  # each look at the clock is 40 s later: the 120 s window ends after a few polls
    monkeypatch.setattr(goodmem, "monotonic", lambda: next(clock))
    monkeypatch.setattr(goodmem, "sleep", lambda _s: None)
    p = _rewrite_with_a_replacement_that_never_indexes(None)
    with pytest.raises(TimeoutError, match="still indexing"):
        p.write_memory("semantic", {"key": "a", "content": "two"})
    assert [i["content"] for i in p.read_memory("semantic", {"search": "one"})["items"]] == ["one"]


def test_a_replacement_whose_status_cannot_be_read_puts_the_old_fact_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(goodmem, "sleep", lambda _s: None)
    p = _rewrite_with_a_replacement_that_never_indexes("PENDING")
    real = p._wait_indexed

    def broken(client, memory):  # the status read answers "not found" for the replacement
        client.memories.delete(id=memory.memory_id)
        return real(client, memory)

    monkeypatch.setattr(p, "_wait_indexed", broken)
    with pytest.raises(RuntimeError, match="could not read the indexing status"):
        p.write_memory("semantic", {"key": "a", "content": "two"})
    assert [i["content"] for i in p.read_memory("semantic", {"search": "one"})["items"]] == ["one"]


def test_metadata_comes_back_with_the_types_it_was_written_with() -> None:
    # the service keeps every number as a double: 1 would come back as 1.0
    space, url = _shared_space()
    p = _provider(space, url, "ag")
    meta = {"i": 1, "f": 1.5, "t": True, "n": None, "s": "1", "l": [1, "a"], "d": {"x": {"y": [2]}}}
    p.write_memory("semantic", {"key": "typed", "content": "typed fact", "metadata": meta})
    got = p.read_memory("semantic", {"search": "typed fact"})["items"][0]["metadata"]
    assert {k: got[k] for k in meta} == meta
    assert type(got["i"]) is int and type(got["l"][0]) is int and type(got["d"]["x"]["y"][0]) is int
    assert "mas_metadata" not in got


def test_the_version_keeps_moving_on_with_every_rewrite_and_is_a_whole_number() -> None:
    space, url = _shared_space()
    p = _provider(space, url, "ag")
    versions = [p.write_memory("semantic", {"key": "k", "content": f"fact number {n}"})["version"] for n in range(4)]
    assert versions == [1, 2, 3, 4]
    assert all(type(v) is int for v in versions)
    assert p.read_memory("semantic", {"search": "fact number 3"})["items"][0]["metadata"]["mas_version"] == 4


def test_a_memory_written_without_exact_types_still_has_a_whole_version() -> None:
    # a memory made before the exact copy existed holds its version as the service returns numbers: a double
    fake = FakeGoodMem("")
    space, url = _shared_space(fake)
    fake.space = space
    p = _provider(space, url, "ag")
    p.write_memory("semantic", {"key": "k", "content": "first"})
    memory = next(iter(fake.memories.values()))
    memory["metadata"] = {k: v for k, v in memory["metadata"].items() if k != "mas_metadata"} | {"mas_version": 2.0}
    assert p.write_memory("semantic", {"key": "k", "content": "second"})["version"] == 3


@pytest.mark.parametrize("search", ["\x00", " ", "\x00\x01\x02", "\t\n", ""])
def test_a_search_with_nothing_to_search_for_is_empty_and_does_not_ask_the_service(search: str) -> None:
    space, url = _shared_space()
    p = _provider(space, url, "ag")
    SERVICES[url] = httpx.MockTransport(lambda request: pytest.fail(f"asked the service: {request.url}"))
    assert p.read_memory("semantic", {"search": search}) == {"status": "ok", "items": [], "count": 0, "has_more": False}


def test_control_characters_are_taken_out_of_a_search_that_has_text() -> None:
    space, url = _shared_space()
    p = _provider(space, url, "ag")
    p.write_memory("semantic", {"key": "k", "content": "alpha beta"})
    got = p.read_memory("semantic", {"search": "\x00alpha\x01 beta"})
    assert [i["key"] for i in got["items"]] == ["k"]


def test_what_a_search_returns_is_the_text_that_was_written_without_the_chunkers_line_break() -> None:
    space, url = _shared_space()
    p = _provider(space, url, "ag")
    for key, text in (("a", "plain text"), ("b", "two lines\nof text")):
        p.write_memory("semantic", {"key": key, "content": text})
    got = {i["key"]: i["content"] for i in p.read_memory("semantic", {"search": "text"})["items"]}
    assert got == {"a": "plain text", "b": "two lines\nof text"}


def test_items_as_near_as_each_other_come_back_in_the_order_of_their_keys_whatever_the_space() -> None:
    answers = []
    for _ in range(3):  # a new space each time: the service orders ties by memory ids, which differ
        space, url = _shared_space()
        p = _provider(space, url, "ag")
        for key in ("d2", "d0", "d3", "d1"):
            p.write_memory("semantic", {"key": key, "content": f"{key} common text"})
        answers.append([i["key"] for i in p.read_memory("semantic", {"search": "common text"})["items"]])
    assert answers[0] == sorted(answers[0]) and answers[0] == answers[1] == answers[2]
