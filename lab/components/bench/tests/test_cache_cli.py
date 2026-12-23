#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``mas-lab cache list`` / ``clear`` on a call-cache store."""

from __future__ import annotations

from mas.library.standard.lib.call_cache import DirCacheStore, material_key


def test_cache_cli_list_clear(tmp_path) -> None:
    from click.testing import CliRunner
    from mas.lab.cli.commands.cache import cache_group

    store = DirCacheStore(tmp_path / "c")
    store.put(material_key({"tool": "a", "n": 1}), {"text": "1"}, material={"tool": "a"})
    store.put(material_key({"tool": "a", "n": 2}), {"text": "2"}, material={"tool": "a"})
    store.put(material_key({"tool": "b", "n": 1}), {"text": "3"}, material={"tool": "b"})
    runner = CliRunner()
    out = runner.invoke(cache_group, ["list", str(tmp_path / "c")]).output
    assert "a\t2" in out and "b\t1" in out and "3 entries" in out
    dry = runner.invoke(cache_group, ["clear", str(tmp_path / "c"), "--name", "a", "--dry-run"])
    assert "would remove 2" in dry.output
    assert len(list(store.entries())) == 3
    runner.invoke(cache_group, ["clear", str(tmp_path / "c"), "--name", "a"])
    assert [e.material["tool"] for e in store.entries()] == ["b"]
    assert runner.invoke(cache_group, ["clear", str(tmp_path / "c")]).exit_code != 0
    runner.invoke(cache_group, ["clear", str(tmp_path / "c"), "--all"])
    assert not list(store.entries())


def test_cache_cli_llm_import(tmp_path) -> None:
    import json

    from click.testing import CliRunner
    from mas.lab.cli.commands.cache import cache_group
    from mas.library.standard.lib.llm.cache import load_cache

    run = tmp_path / "run"
    (run / "traces").mkdir(parents=True)
    (run / "result.json").write_text(json.dumps({"status": "ok"}))
    start = {"kind": "llm_call_start", "call_id": "c1", "model": "m", "messages": [{"role": "user", "content": "hi"}]}
    end = {"kind": "llm_call_end", "call_id": "c1", "output": "hello", "next_step": "STOP"}
    (run / "traces" / "events.jsonl").write_text("\n".join(json.dumps(e) for e in (start, end)) + "\n")
    runner = CliRunner()
    args = ["llm", "import", str(run), "--cache-path", str(tmp_path / "llm.json")]
    assert "would import 1 entry" in runner.invoke(cache_group, [*args, "--dry-run"]).output
    assert "imported 1 entry" in runner.invoke(cache_group, args).output
    stored = list(load_cache(tmp_path / "llm.json").values())
    assert [(e["text"], e["model"]) for e in stored] == [("hello", "m")]
    listing = lambda: runner.invoke(cache_group, ["list", str(tmp_path / "llm.json")]).output  # noqa: E731
    assert "m\t1" in listing()
    # an LLM entry is named by its model: clearing another name keeps it, clearing its own removes it
    assert "removed 0" in runner.invoke(cache_group, ["clear", str(tmp_path / "llm.json"), "--name", "other"]).output
    assert "removed 1" in runner.invoke(cache_group, ["clear", str(tmp_path / "llm.json"), "--name", "m"]).output
    assert "0 entries" in listing()


def test_cache_cli_names_an_entry_without_a_model_llm(tmp_path) -> None:
    import json

    from click.testing import CliRunner
    from mas.lab.cli.commands.cache import cache_group

    store = tmp_path / "old.json"
    store.write_text(json.dumps({"k1": "plain text answer", "k2": {"next_step": "STOP", "text": "x"}}))
    out = CliRunner().invoke(cache_group, ["list", str(store)]).output
    assert "llm\t2" in out
