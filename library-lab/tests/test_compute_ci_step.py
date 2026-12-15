#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""compute_ci: grouping, pre-aggregation, extra columns and the step around them. No network."""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from mas.lab.benchmark.pipeline.executor import ExecutionContext
from mas.library.lab.steps.eval.compute_ci import ComputeCIStep, _compute_level

CSV = (
    "scenario,metric,item_id,run_idx,value,cost\n"
    "A,m1,i1,0,0.5,10\nA,m1,i1,1,0.7,10\nA,m1,i2,0,0.9,20\nA,m1,i2,1,0.7,20\n"
    "A,m2,i1,0,0.1,10\nA,m2,i1,1,0.3,10\nA,m2,i2,0,0.2,20\nA,m2,i2,1,0.2,20\n"
    "B,m1,i1,0,1.0,30\nB,m1,i1,1,1.0,30\nB,m1,i2,0,1.0,50\nB,m1,i2,1,1.0,50\n"
)


def _frame() -> pd.DataFrame:
    from io import StringIO

    return pd.read_csv(StringIO(CSV))


def _level(df: pd.DataFrame, **overrides) -> pd.DataFrame:
    args = {
        "groupby": ["scenario", "metric"],
        "extra_cols": [],
        "pre_aggregate": None,
        "value_col": "value",
        "metric_col": "metric",
        "ci_method": "t",
        "ci_level": 0.95,
        "min_runs": 2,
        "step_name": "ci",
        "level_name": "default",
    }
    return _compute_level(df, **{**args, **overrides})


def _ctx(tmp_path: Path) -> ExecutionContext:
    return ExecutionContext(
        pipeline=SimpleNamespace(config_path=tmp_path / "p.yaml", name="p"),
        output_dir=tmp_path,
        cache_manager=SimpleNamespace(),
    )


def _row(summary: pd.DataFrame, **keys) -> pd.Series:
    rows = summary
    for key, value in keys.items():
        rows = rows[rows[key] == value]
    assert len(rows) == 1
    return rows.iloc[0]


def test_each_group_gets_its_mean_count_and_an_interval_around_the_mean() -> None:
    # kills: a group row built with the wrong keys, count or interval order
    summary = _level(_frame())
    row = _row(summary, scenario="A", metric="m1")
    assert row["mean"] == pytest.approx(0.7)
    assert row["n"] == 4
    assert row["ci_low"] < row["mean"] < row["ci_high"]
    assert row["ci_half"] == pytest.approx((row["ci_high"] - row["ci_low"]) / 2)
    assert (row["ci_method"], row["ci_level"]) == ("t", 0.95)
    assert len(summary) == 3


def test_a_group_of_equal_values_has_no_spread() -> None:
    # kills: a zero-variance group giving a nan or a wide interval
    row = _row(_level(_frame()), scenario="B", metric="m1")
    assert row["mean"] == 1.0 and row["std"] == 0.0
    assert row["ci_low"] == row["ci_high"] == 1.0


def test_a_single_group_column_is_read_as_one_key() -> None:
    # kills: a scalar group key that is not wrapped into a tuple
    summary = _level(_frame(), groupby=["scenario"])
    assert sorted(summary["scenario"]) == ["A", "B"]
    assert _row(summary, scenario="B")["n"] == 4


def test_a_group_below_min_runs_is_kept_and_warned_about(caplog: pytest.LogCaptureFixture) -> None:
    # kills: a short group dropped, or no warning that its interval is unreliable
    df = _frame().iloc[:1]
    with caplog.at_level("WARNING"):
        summary = _level(df, min_runs=2)
    assert len(summary) == 1 and summary.iloc[0]["n"] == 1
    assert "only 1 obs" in caplog.text


def test_pre_aggregation_makes_the_unit_the_item_not_the_run() -> None:
    # kills: runs counted as independent observations after the pre-aggregation
    summary = _level(
        _frame(),
        pre_aggregate={"by": ["scenario", "metric", "item_id"], "agg": "mean"},
    )
    row = _row(summary, scenario="A", metric="m1")
    assert row["n"] == 2  # two items, not four runs
    assert row["mean"] == pytest.approx((0.6 + 0.8) / 2)


def test_pre_aggregation_can_use_another_function() -> None:
    # kills: the agg option of a pre-aggregation ignored (always the mean)
    summary = _level(
        _frame(),
        pre_aggregate={"by": ["scenario", "metric", "item_id"], "agg": "max"},
    )
    row = _row(summary, scenario="A", metric="m1")
    assert row["n"] == 2
    assert row["mean"] == pytest.approx((0.7 + 0.9) / 2)


def test_pre_aggregation_by_a_missing_column_is_refused() -> None:
    # kills: a typo in pre_aggregate.by reaching pandas as a KeyError
    with pytest.raises(ValueError, match="pre_aggregate.by columns not in DataFrame"):
        _level(_frame(), pre_aggregate={"by": ["nope"]})


def test_a_missing_group_or_value_column_is_refused() -> None:
    # kills: a bad groupby or value_col surfacing as a pandas error
    with pytest.raises(ValueError, match="groupby columns not in DataFrame"):
        _level(_frame(), groupby=["nope"])
    with pytest.raises(ValueError, match="value column 'nope' not in DataFrame"):
        _level(_frame(), value_col="nope")


def test_an_extra_column_gets_its_own_interval_once_per_item_and_run() -> None:
    # kills: an extra column counted once per metric, or merged onto the wrong rows
    summary = _level(_frame(), extra_cols=["cost"])
    for metric in ("m1", "m2"):
        row = _row(summary, scenario="A", metric=metric)
        assert row["cost_n"] == 4  # 2 items x 2 runs, not x 2 metrics
        assert row["cost_mean"] == pytest.approx(15.0)
        assert row["cost_ci_low"] < row["cost_mean"] < row["cost_ci_high"]
    assert _row(summary, scenario="B", metric="m1")["cost_mean"] == pytest.approx(40.0)


def test_an_extra_column_that_is_not_there_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    # kills: an absent extra column failing the level instead of being skipped
    with caplog.at_level("WARNING"):
        summary = _level(_frame(), extra_cols=["absent"])
    assert "absent" in caplog.text
    assert not any(c.startswith("absent_") for c in summary.columns)


def test_the_extra_column_pre_aggregates_with_the_value_column() -> None:
    # kills: extra columns left out of a pre-aggregation, so they vanish from the level
    summary = _level(
        _frame(),
        extra_cols=["cost"],
        pre_aggregate={"by": ["scenario", "metric", "item_id"], "agg": "mean"},
    )
    row = _row(summary, scenario="A", metric="m1")
    assert row["cost_mean"] == pytest.approx(15.0)
    assert row["cost_n"] == 2


async def test_the_step_reads_a_file_and_returns_every_level(tmp_path: Path) -> None:
    # kills: levels not named in the output, or the first level not under ``df``
    (tmp_path / "results.csv").write_text(CSV, encoding="utf-8")
    step = ComputeCIStep(
        "ci",
        {
            "data": "results.csv",
            "levels": [
                {"name": "scenario_metric"},
                {"name": "scenario", "groupby": ["scenario"]},
            ],
        },
    )
    out = await step.execute(_ctx(tmp_path))
    assert out.data["df"] is out.data["df_scenario_metric"]
    assert len(out.data["df_scenario_metric"]) == 3 and len(out.data["df_scenario"]) == 2
    assert out.metadata["levels"] == {"scenario_metric": 3, "scenario": 2}
    assert out.files == []


async def test_the_step_filters_metrics_and_persists_each_level(tmp_path: Path) -> None:
    # kills: the metric filter ignored, or a level not written next to the first
    (tmp_path / "results.csv").write_text(CSV, encoding="utf-8")
    step = ComputeCIStep(
        "ci",
        {
            "data": "results.csv",
            "metrics": ["m1"],
            "output": "ci.csv",
            "levels": [{"name": "a"}, {"name": "b", "groupby": ["scenario"]}],
        },
    )
    out = await step.execute(_ctx(tmp_path))
    assert set(out.data["df_a"]["metric"]) == {"m1"}
    assert len(out.files) == 2 and all(p.exists() for p in out.files)
    assert out.files[1].name.endswith("_b.csv")


async def test_the_step_refuses_what_it_cannot_run(tmp_path: Path) -> None:
    # kills: a missing source, a level with no name or a filter that empties the data passing silently
    (tmp_path / "results.csv").write_text(CSV, encoding="utf-8")
    ctx = _ctx(tmp_path)
    with pytest.raises(ValueError, match="'data' required"):
        await ComputeCIStep("ci", {}).execute(ctx)
    with pytest.raises(ValueError, match="must have a 'name'"):
        await ComputeCIStep("ci", {"data": "results.csv", "levels": [{"groupby": ["scenario"]}]}).execute(ctx)
    with pytest.raises(ValueError, match="no rows remain"):
        await ComputeCIStep("ci", {"data": "results.csv", "metrics": ["none"]}).execute(ctx)


def test_a_normal_interval_is_narrower_than_a_t_interval_on_few_runs() -> None:
    # kills: the ci_method option ignored by the level
    t = _row(_level(_frame(), ci_method="t"), scenario="A", metric="m1")
    normal = _row(_level(_frame(), ci_method="normal"), scenario="A", metric="m1")
    assert normal["ci_method"] == "normal"
    assert (normal["ci_high"] - normal["ci_low"]) < (t["ci_high"] - t["ci_low"])
    assert not math.isnan(normal["ci_half"])


def test_an_extra_column_is_grouped_by_one_column_when_the_level_has_one() -> None:
    # kills: a scalar group key of the extra-column interval not wrapped into a tuple
    summary = _level(_frame(), groupby=["scenario"], extra_cols=["cost"])
    row = _row(summary, scenario="A")
    assert row["cost_n"] == 4  # 2 items x 2 runs: the two metrics repeat each (item, run), once is kept
    assert row["cost_mean"] == pytest.approx(15.0)


async def test_the_step_with_no_levels_computes_one_default_level(tmp_path: Path) -> None:
    # kills: a step with the top-level groupby only returning nothing, or under another name
    (tmp_path / "results.csv").write_text(CSV, encoding="utf-8")
    out = await ComputeCIStep("ci", {"data": "results.csv", "groupby": ["scenario"]}).execute(_ctx(tmp_path))
    assert set(out.data) == {"df", "df_default"}
    assert sorted(out.data["df"]["scenario"]) == ["A", "B"]
    assert out.metadata["levels"] == {"default": 2}
