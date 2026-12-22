#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0


"""Benchmark result reporting and post-processing."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _normalize_df(df):
    """Ensure DataFrame has expected columns regardless of CSV schema variant."""
    df = df.copy()
    if "success" not in df.columns and "status" in df.columns:
        df["success"] = df["status"].str.lower().isin(("ok", "success", "passed", "true"))
    if "latency_ms" not in df.columns and "elapsed_ms" in df.columns:
        df["latency_ms"] = df["elapsed_ms"]
    if "tokens" not in df.columns:
        df["tokens"] = 0
    if "run_id" not in df.columns and "run" in df.columns:
        df["run_id"] = df["run"]
    return df


def print_benchmark_summary(df, n_scenarios: int, n_tests: int, n_runs_per_test: int):
    """Print 3-level benchmark statistics: scenario, test, run.

    Args:
        df: DataFrame with columns: scenario, item_id, run_id, success, latency_ms, tokens
            (or their equivalents: status/elapsed_ms/run which are auto-normalized)
        n_scenarios: Number of unique scenarios (scenario level)
        n_tests: Number of unique (scenario × item) pairs (test level)
        n_runs_per_test: Number of runs per test (run level)
    """
    import numpy as np

    df = _normalize_df(df)

    total_runs = len(df)
    total_success = df["success"].sum()
    total_fail = total_runs - total_success

    print()
    print("=" * 80)
    print("  BENCHMARK RESULTS")
    print("=" * 80)
    print(
        f"  {n_scenarios} scenarios × {n_tests // max(n_scenarios, 1)} items × {n_runs_per_test} runs"
        f" = {total_runs} executions"
    )
    print(
        f"  Success: {total_success}/{total_runs} ({100 * total_success / max(total_runs, 1):.0f}%)"
        f"   Failed: {total_fail}"
    )
    print()

    # ── Level 1: Scenario (per variant) ─────────────────────────────────
    print("─" * 80)
    print("  SCENARIO LEVEL")
    print("─" * 80)

    scenario_stats = (
        df.groupby("scenario")
        .agg(
            runs=("success", "count"),
            successes=("success", "sum"),
            latency_mean=("latency_ms", "mean"),
            latency_std=("latency_ms", "std"),
            tokens_mean=("tokens", "mean"),
        )
        .reset_index()
    )
    scenario_stats["success_rate"] = 100 * scenario_stats["successes"] / scenario_stats["runs"]
    scenario_stats = scenario_stats.sort_values("scenario")

    # Print header
    print(f"  {'Scenario':<28s} {'Runs':>5s} {'Pass':>5s} {'Rate':>6s} {'Latency (ms)':>14s} {'Tokens':>8s}")
    print(f"  {'─' * 28} {'─' * 5} {'─' * 5} {'─' * 6} {'─' * 14} {'─' * 8}")

    for _, row in scenario_stats.iterrows():
        std_str = f"±{row['latency_std']:.0f}" if not np.isnan(row["latency_std"]) else ""
        print(
            f"  {row['scenario']:<28s} {int(row['runs']):>5d} {int(row['successes']):>5d}"
            f" {row['success_rate']:>5.0f}%"
            f" {row['latency_mean']:>7.0f} {std_str:>6s}"
            f" {row['tokens_mean']:>8.0f}"
        )
    print()

    # ── Level 2: Test (per variant × item) ──────────────────────────────
    print("─" * 80)
    print("  TEST LEVEL (per scenario × item)")
    print("─" * 80)

    test_stats = (
        df.groupby(["scenario", "item_id"])
        .agg(
            runs=("success", "count"),
            successes=("success", "sum"),
            latency_mean=("latency_ms", "mean"),
            latency_std=("latency_ms", "std"),
        )
        .reset_index()
    )
    test_stats["success_rate"] = 100 * test_stats["successes"] / test_stats["runs"]

    # Summary per scenario (how many tests passed vs failed)
    test_stats["all_passed"] = test_stats["successes"] == test_stats["runs"]

    test_summary = (
        test_stats.groupby("scenario")
        .agg(
            tests=("item_id", "count"),
            tests_all_pass=("all_passed", "sum"),
            latency_cv=("latency_std", "mean"),  # mean of per-test std = run consistency
        )
        .reset_index()
    )
    test_summary = test_summary.sort_values("scenario")

    print(f"  {'Scenario':<28s} {'Tests':>6s} {'All-pass':>9s} {'Consistency':>12s}")
    print(f"  {'─' * 28} {'─' * 6} {'─' * 9} {'─' * 12}")

    for _, row in test_summary.iterrows():
        cv_str = f"±{row['latency_cv']:.0f}ms" if not np.isnan(row["latency_cv"]) else "n/a"
        print(
            f"  {row['scenario']:<28s} {int(row['tests']):>6d}"
            f" {int(row['tests_all_pass']):>4d}/{int(row['tests']):>d}"
            f" {cv_str:>12s}"
        )
    print()

    # ── Level 3: Run (individual executions) ────────────────────────────
    print("─" * 80)
    print("  RUN LEVEL (individual executions)")
    print("─" * 80)

    # Use numeric 'run' column if available; fall back to 'run_id'
    run_col = "run" if "run" in df.columns else "run_id"
    run_stats = (
        df.groupby(run_col)
        .agg(
            count=("success", "count"),
            successes=("success", "sum"),
            latency_mean=("latency_ms", "mean"),
        )
        .reset_index()
    )
    run_stats["success_rate"] = 100 * run_stats["successes"] / run_stats["count"]

    print(f"  {'Run':>5s} {'Executions':>11s} {'Pass':>5s} {'Rate':>6s} {'Avg latency':>12s}")
    print(f"  {'─' * 5} {'─' * 11} {'─' * 5} {'─' * 6} {'─' * 12}")

    for _, row in run_stats.iterrows():
        run_label = str(row[run_col])
        print(
            f"  {run_label:>5s} {int(row['count']):>11d}"
            f" {int(row['successes']):>5d} {row['success_rate']:>5.0f}%"
            f" {row['latency_mean']:>9.0f} ms"
        )

    print()
    print("=" * 80)
    print()
