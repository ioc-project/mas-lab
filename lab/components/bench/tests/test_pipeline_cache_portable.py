#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pipeline step caches hold paths relative to the output folder and read them back."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from mas.lab.benchmark.pipeline.cache import CacheManager, _decode_paths, _encode_paths
from mas.lab.benchmark.pipeline.models import StepOutput


def _cache(tmp_path: Path) -> CacheManager:
    return CacheManager(tmp_path / "out" / ".cache")


def test_paths_are_encoded_relative_to_the_base_and_decoded_to_the_same_kind(tmp_path: Path) -> None:
    trace = tmp_path / "traces" / "a.jsonl"
    trace.parent.mkdir()
    trace.write_text("{}")
    value = {"p": trace, "s": str(trace), "n": [trace, {"deep": str(trace)}], "plain": "/api/x", "k": 3}
    encoded = _encode_paths(value, tmp_path / "out")
    assert str(tmp_path) not in json.dumps(encoded)
    assert encoded["plain"] == "/api/x" and encoded["k"] == 3
    decoded = _decode_paths(encoded, tmp_path / "out")
    assert decoded["p"] == trace.resolve() and isinstance(decoded["p"], Path)
    assert decoded["s"] == str(trace.resolve())
    assert decoded["n"] == [trace.resolve(), {"deep": str(trace.resolve())}]


def test_a_step_output_round_trips_without_a_host_path_on_disk(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    figure = tmp_path / "out" / "fig.svg"
    figure.parent.mkdir(parents=True, exist_ok=True)
    figure.write_text("<svg/>")
    cache.save_output("plot", StepOutput(data={"fig": figure}, files=[figure], metadata={"out": str(figure)}))
    text = (cache.cache_dir / "plot" / "output.json").read_text()
    assert str(tmp_path) not in text
    loaded = cache.load_output("plot")
    assert loaded.files == [figure.resolve()]
    assert loaded.data["fig"] == figure.resolve()
    assert loaded.metadata["out"] == str(figure.resolve())


def test_a_dataframe_is_stored_by_file_name_and_read_back(tmp_path: Path) -> None:
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    cache = _cache(tmp_path)
    cache.save_output("table", StepOutput(data={"df": pd.DataFrame({"a": [1, 2]})}))
    meta = json.loads((cache.cache_dir / "table" / "output.json").read_text())
    assert meta["data"]["df"] == {"__type__": "dataframe", "path": "df.parquet"}
    assert cache.load_output("table").data["df"]["a"].tolist() == [1, 2]


def test_a_missing_or_unreadable_output_is_a_miss(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    assert cache.load_output("none") is None
    (cache.cache_dir / "bad").mkdir()
    (cache.cache_dir / "bad" / "output.json").write_text("{not json")
    assert cache.load_output("bad") is None


def test_an_entry_written_with_a_host_path_runs_the_step_again(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    (cache.cache_dir / "old").mkdir()
    old = {"data": {"fig": {"__type__": "path", "value": "/home/someone/fig.svg"}}, "files": [], "metadata": {}}
    (cache.cache_dir / "old" / "output.json").write_text(json.dumps(old))
    assert cache.load_output("old") is None


def test_a_missing_parquet_is_a_miss(tmp_path: Path) -> None:
    pytest.importorskip("pandas")
    cache = _cache(tmp_path)
    (cache.cache_dir / "t").mkdir()
    meta = {"data": {"df": {"__type__": "dataframe", "path": "df.parquet"}}, "files": [], "metadata": {}}
    (cache.cache_dir / "t" / "output.json").write_text(json.dumps(meta))
    assert cache.load_output("t") is None


def test_without_pandas_plain_values_are_still_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)  # an import of pandas now raises ImportError
    cache = _cache(tmp_path)
    cache.save_output("plain", StepOutput(data={"n": 3}))
    assert cache.load_output("plain").data == {"n": 3}
