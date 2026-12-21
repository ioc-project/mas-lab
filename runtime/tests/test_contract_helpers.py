#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The plain helpers of the contracts, the spec readers and the formatters of the driver, one behaviour each."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mas.runtime.contracts import model_catalog as mc
from mas.runtime.contracts import object_store as store
from mas.runtime.driver import obs_tap
from mas.runtime.machines import checks
from mas.runtime.session import memory_sync
from mas.runtime.spec import tool_refs


def _tool_file(directory, name: str) -> str:
    (directory / "tool.yaml").write_text(f"kind: Tool\nmetadata:\n  name: {name}\n", encoding="utf-8")
    return "tool.yaml"


def test_a_tool_ref_gives_the_name_of_the_file_it_points_at(tmp_path) -> None:
    ref = _tool_file(tmp_path, "searcher")
    assert tool_refs.tool_name_from_ref(ref, base_dir=tmp_path) == "searcher"
    assert tool_refs.tool_entry_name({"ref": ref}, base_dir=tmp_path) == "searcher"


def test_a_tool_ref_that_does_not_resolve_gives_nothing(tmp_path) -> None:
    (tmp_path / "list.yaml").write_text("- a\n", encoding="utf-8")
    assert tool_refs.tool_name_from_ref("", base_dir=tmp_path) is None
    assert tool_refs.tool_name_from_ref("missing.yaml", base_dir=tmp_path) is None
    assert tool_refs.tool_name_from_ref("../outside.yaml", base_dir=tmp_path) is None
    assert tool_refs.tool_name_from_ref("list.yaml", base_dir=tmp_path) is None
    assert tool_refs.tool_name_from_ref("x.yaml", base_dir=None) is None


@pytest.mark.parametrize(
    ("ref", "expected"),
    [("pkg://a/b.yaml", True), ("a:b", True), ("/abs:x", False), ("dir/x:y", False), ("plain.yaml", False)],
)
def test_a_scheme_ref_is_told_from_a_path(ref: str, expected: bool) -> None:
    assert tool_refs._looks_like_scheme_ref(ref) is expected


def test_tool_entries_are_named_whatever_their_shape(tmp_path) -> None:
    ref = _tool_file(tmp_path, "searcher")
    assert tool_refs.tool_entry_name("calc") == "calc"
    assert tool_refs.tool_entry_name("") is None
    assert tool_refs.tool_entry_name(3) is None
    assert tool_refs.tool_entry_name({"id": "x"}) == "x"
    assert tool_refs.tool_entry_name({"ref": ref}) is None


def test_the_refs_of_a_manifest_are_expanded_to_names(tmp_path) -> None:
    ref = _tool_file(tmp_path, "searcher")
    manifest = {"kind": "Agent", "spec": {"tools": [{"ref": ref}, "calc", {"name": "x"}]}}
    out = tool_refs.resolve_manifest_tool_refs(manifest, tmp_path)
    assert [t if isinstance(t, str) else t["name"] for t in out["spec"]["tools"]] == ["searcher", "calc", "x"]
    assert "name" not in manifest["spec"]["tools"][0]
    tool_refs.resolve_manifest_tool_refs(manifest, tmp_path, inplace=True)
    assert manifest["spec"]["tools"][0]["name"] == "searcher"
    assert tool_refs.tools_with_resolved_names([{"ref": ref}], tmp_path)[0]["name"] == "searcher"


def test_a_manifest_with_nothing_to_expand_is_returned_as_it_is(tmp_path) -> None:
    plain = {"spec": {"tools": ["a", {"name": "b"}]}}
    assert tool_refs.resolve_manifest_tool_refs(plain, tmp_path) is plain
    assert tool_refs.resolve_manifest_tool_refs(plain, None) is plain
    assert tool_refs.resolve_manifest_tool_refs({"spec": {"tools": "no"}}, tmp_path) == {"spec": {"tools": "no"}}
    assert tool_refs.tools_with_resolved_names([], tmp_path) == []
    unresolved = {"spec": {"tools": [{"ref": "gone.yaml"}]}}
    assert tool_refs.resolve_manifest_tool_refs(unresolved, tmp_path, inplace=True) is unresolved


def test_the_tools_a_spec_turned_off_are_named() -> None:
    spec = {"tools": [{"name": "a", "enabled": False}, {"name": "b"}, {"name": " ", "enabled": False}, "c"]}
    assert tool_refs.disabled_tool_names(spec) == frozenset({"a"})
    assert tool_refs.disabled_tool_names(None) == frozenset()


def test_an_exchange_is_printed_as_the_step_it_is() -> None:
    snap = obs_tap.ExchangeSnapshot(messages=[{"role": "user", "content": "hi"}], tools=[{"function": {"name": "t"}}])
    text = obs_tap.format_exchange_snapshot(snap)
    assert "[user]" in text and "  hi" in text and "  - t" in text
    assert obs_tap.format_exchange_snapshot(obs_tap.ExchangeSnapshot(tool_name="t", arguments={"a": 1})).startswith(
        "tool=t\n"
    )
    assert obs_tap.format_exchange_snapshot(obs_tap.ExchangeSnapshot(note="n")) == "n"


def test_messages_are_printed_by_role() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "be brief"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "t"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "result"},
        {"role": "tool", "content": ""},
        {"role": "user", "content": [{"type": "text", "text": "see"}, {"type": "image", "sha256": "ab" * 32}, 3]},
        {"role": "user", "content": ""},
    ]
    text = obs_tap.format_llm_messages(messages)
    assert "[system]" in text and "id=c1 name=t" in text and "[tool call_id=c1]" in text and "(empty)" in text
    assert "[image sha256:" in text and "  see" in text


def test_a_tool_invoke_and_a_response_are_printed() -> None:
    assert obs_tap.format_tool_invoke("t") == "tool=t\nargs={}"
    assert "args=" in obs_tap.format_tool_invoke("t", {"a": {1, 2}})
    assert obs_tap.format_llm_response(text="boom", response_kind="ERROR") == "ERROR: boom"
    call = obs_tap.format_llm_response(text="x", next_step="TOOL_CALL", tool_name="t", tool_arguments={"a": 1})
    assert "content:" in call and "name: t" in call and '"a": 1' in call
    assert obs_tap.format_llm_response(next_step="HANDOFF") == "next_step: HANDOFF"
    assert obs_tap.format_llm_response(next_step="STOP") == ""


def test_a_catalog_setting_clamps_a_number_and_leaves_the_rest() -> None:
    setting = mc.ModelSetting(minimum=1, maximum=10)
    assert setting.clamp(50) == 10 and setting.clamp(0) == 1 and setting.clamp(2.5) == 2.5
    assert setting.clamp(None) is None and setting.clamp(True) is True and setting.clamp("x") == "x"


def test_a_model_row_says_what_it_supports() -> None:
    info = mc.ModelInfo(
        name="m", settings={"temperature": mc.ModelSetting(maximum=1), "top_k": mc.ModelSetting(supported=False)}
    )
    assert info.setting("temperature") is info.settings["temperature"]
    assert info.supports("temperature") and not info.supports("top_k") and info.supports("anything")
    assert not info.supports("think")
    assert info.clamp("temperature", 5) == 1 and info.clamp("other", 5) == 5


def test_a_catalog_row_error_names_the_row() -> None:
    err = mc.CatalogRowInvalid("m", "context_window")
    assert (err.model, err.field) == ("m", "context_window") and "context_window" in str(err)
    assert "detail" in str(mc.CatalogRowInvalid("m", "f", "detail"))


def test_the_null_catalog_knows_nothing() -> None:
    null = mc.NullCatalog()
    assert null.info("m") is None and null.canonical(None, " m ", "n") == "m" and null.canonical() == ""
    assert null.alias("a", "m") is False and null.extend({}) == () and null.digest() == ""
    assert isinstance(null, mc.ModelCatalogContract)
    assert mc.accepts_modality(null, "m", "image")


def test_a_model_takes_the_modalities_it_lists() -> None:
    row = mc.ModelInfo(name="m", modalities={"input": ("text",), "output": ()})
    catalog = SimpleNamespace(info=lambda model: row if model == "m" else None)
    assert mc.accepts_modality(catalog, "m", "text") and not mc.accepts_modality(catalog, "m", "image")
    assert not mc.accepts_modality(catalog, "m", "text", "output")
    assert mc.accepts_modality(catalog, "other", "image")


def test_the_cost_of_a_call_is_priced_from_the_rows_of_the_catalog(monkeypatch) -> None:
    pricing = {"input_per_million_tokens": 2.0, "output_per_million_tokens": 4.0}
    row = mc.ModelInfo(name="m", pricing=pricing)
    monkeypatch.setattr(mc, "current_catalog", lambda: SimpleNamespace(info=lambda m: row if m == "m" else None))
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}
    assert mc.estimate_model_cost_usd("m", usage) == pytest.approx(4.0)
    cached = {**usage, "prompt_tokens_details": {"cached_tokens": 400_000}}
    over = {"cached_input_per_million_tokens": 1.0}
    assert mc.estimate_model_cost_usd("m", cached, pricing_override=over) == pytest.approx(3.6)
    assert mc.estimate_model_cost_usd("other", usage) is None
    assert mc.estimate_model_cost_usd("m", None) is None
    assert mc.estimate_model_cost_usd("m", {"prompt_tokens": 1}) is None
    assert mc.estimate_model_cost_usd("m", {"prompt_tokens": "x", "completion_tokens": 1}) is None
    bad = {"input_per_million_tokens": "x", "output_per_million_tokens": 1}
    assert mc.estimate_model_cost_usd("m", usage, pricing_override=bad) is None
    neg = {"input_per_million_tokens": -1, "output_per_million_tokens": 1}
    assert mc.estimate_model_cost_usd("m", usage, pricing_override=neg) is None


def test_a_blob_is_keyed_by_its_digest() -> None:
    key = store.digest_of(b"abc")
    assert store.is_key(key) and not store.is_key("abc") and not store.is_key(3)
    assert store.check_key(key) == key
    with pytest.raises(store.KeyRefused):
        store.check_key("nope")
    assert store.keyed(b"abc", None) == key and store.keyed(bytearray(b"abc"), key) == key
    with pytest.raises(store.KeyRefused):
        store.keyed(b"abc", "0" * 64)
    with pytest.raises(TypeError):
        store.keyed("abc", None)  # type: ignore[arg-type]


def test_a_store_that_is_full_says_by_how_much() -> None:
    err = store.StoreFull(10, 12, 5)
    assert (err.used, err.cap, err.needed) == (10, 12, 5) and "12" in str(err)
    assert store.StoreUnavailable.retryable is True


def test_the_store_named_by_a_ref_must_be_installed() -> None:
    with pytest.raises(store.ObjectStoreError):
        store.new_object_store({"type": "no_such_store"})


def test_the_working_memory_of_an_instance_goes_in_and_out() -> None:
    class Ctx:
        def __init__(self) -> None:
            self.state: Any = None
            self.cleared = False

        def clear_state(self) -> None:
            self.cleared = True

        def import_state(self, snap: Any) -> None:
            self.state = snap

        def export_state(self) -> Any:
            return {"buf": 1}

    class Memory:
        def __init__(self) -> None:
            self.rows: dict[tuple[str, str], Any] = {}

        def get(self, key: str, agent: str) -> Any:
            return self.rows.get((key, agent))

        def put(self, key: str, agent: str, snap: Any) -> None:
            self.rows[(key, agent)] = snap

    ctx, mem = Ctx(), Memory()
    inst = SimpleNamespace(driver=SimpleNamespace(ctx=ctx), working_memory=SimpleNamespace(persistent=True))
    memory_sync.sync_working_memory_in(inst, memory_key="k", agent_id="a", registry=mem)  # type: ignore[arg-type]
    assert ctx.cleared
    memory_sync.sync_working_memory_out(inst, memory_key="k", agent_id="a", registry=mem)  # type: ignore[arg-type]
    memory_sync.sync_working_memory_in(inst, memory_key="k", agent_id="a", registry=mem)  # type: ignore[arg-type]
    assert ctx.state == {"buf": 1}
    off = SimpleNamespace(driver=SimpleNamespace(ctx=Ctx()), working_memory=SimpleNamespace(persistent=False))
    assert not memory_sync.is_persistent(off)
    memory_sync.sync_working_memory_out(off, memory_key="k2", agent_id="a", registry=mem)  # type: ignore[arg-type]
    assert ("k2", "a") not in mem.rows
    bare = SimpleNamespace(driver=SimpleNamespace(ctx=None))
    memory_sync.sync_working_memory_in(bare, memory_key="k", agent_id="a", registry=mem)  # type: ignore[arg-type]
    memory_sync.sync_working_memory_out(bare, memory_key="k", agent_id="a", registry=mem)  # type: ignore[arg-type]


def test_a_machine_module_may_not_import_the_world() -> None:
    assert checks.import_problems("import os\nfrom json import loads\n") == []
    bad = checks.import_problems("import socket\nfrom mas.runtime.driver.executors import gov\n", "m")
    assert "m: imports socket" in bad and any("executors" in b for b in bad)
    checks.verify_imports()


def test_a_command_without_an_executor_is_named() -> None:
    from mas.runtime.machines.spec import SPECS, load

    machine = load(next(iter(sorted(SPECS.glob("*.yaml")))).stem)
    assert checks.executor_problems(machine, {}) == [
        f"{machine.name}: {name} has no executor (group {name.partition('.')[0]!r})"
        for _local, name, _answers in machine.effects
    ]
    assert checks.CheckFailed.__mro__[1] is ValueError
