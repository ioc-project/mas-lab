#  Copyright (c) 2026 PAIR Systems, Inc.
#  SPDX-License-Identifier: Apache-2.0
"""eval_recall: score each run of goodmem.lab from ``events.jsonl``, with no judge model.

Per run (one row of ``recall_runs.csv``):

``answer_correct``  1 when the last complete model answer holds every word of the item's ``answer_contains``.
``searched``        1 when the model called the search tool of the memory (``search_tool``).
``retrieved_ids``   keys of the facts the search returned (empty when the facts came through the prompt).
``recall``          share of the item's ``expected_facts`` among the retrieved keys (empty for a k0 item or no search).

``answer_correct`` compares the prompt path and the tools path on the same footing: either way the model has to
know the fact. ``recall`` says whether the memory returned the right facts when the model asked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from mas.lab.benchmark.pipeline import PipelineStep, StepOutput, register_step_type
from mas.lab.benchmark.pipeline.artifact_paths import resolve_step_artifact_path, resolve_step_input_path
from mas.library.standard.lib.observability.trace_io import read_trace_text

if TYPE_CHECKING:
    from mas.lab.benchmark.pipeline import ExecutionContext


def load_items(path: Path) -> dict[str, dict[str, Any]]:
    """Dataset items by id."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(item["id"]): item for item in (doc.get("spec", {}).get("items") or [])}


def read_events(run_dir: Path) -> list[dict[str, Any]]:
    from mas.lab.benchmark.cache.trace_store import resolve_run_events_path

    events_path = resolve_run_events_path(run_dir)
    if events_path is None:
        return []
    events = []
    for line in read_trace_text(events_path).splitlines():
        if line.strip():
            record = json.loads(line)
            if isinstance(record, dict):
                events.append(record)
    return events


def final_answer(events: list[dict[str, Any]]) -> str:
    """The last model output that ended with ``finish_reason: stop``."""
    answers = [
        str(e.get("output") or "")
        for e in events
        if e.get("kind") == "llm_call_end" and e.get("finish_reason") == "stop"
    ]
    return answers[-1] if answers else ""


def retrieved_keys(events: list[dict[str, Any]], search_tool: str) -> tuple[bool, list[str]]:
    """Whether the search tool was called, and the keys it returned.

    The ``memory`` system plugin answers ``{query, count, items: [{key, content, metadata}]}``. A trace holds that
    answer as an object, wrapped in ``result`` envelopes, or as a JSON string in ``output``.
    """
    searched = False
    keys: list[str] = []
    for event in events:
        if event.get("kind") != "tool_call_end" or event.get("tool_name") != search_tool:
            continue
        searched = True
        result = event.get("result", event.get("output"))
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError:
                continue
        while isinstance(result, dict) and "result" in result and len(result) <= 5:
            result = result["result"]
        if not isinstance(result, dict):
            continue
        keys.extend(
            str(item["key"]) for item in result.get("items") or [] if isinstance(item, dict) and item.get("key")
        )
    return searched, keys


def score(item: dict[str, Any], events: list[dict[str, Any]], search_tool: str) -> dict[str, Any]:
    answer = final_answer(events).lower()
    words = [str(w).lower() for w in item.get("answer_contains") or []]
    searched, keys = retrieved_keys(events, search_tool)
    expected = {str(k) for k in item.get("expected_facts") or []}
    recall = len(expected & set(keys)) / len(expected) if expected and searched else None
    return {
        "answer_correct": int(bool(answer) and all(w in answer for w in words)),
        "searched": int(searched),
        "retrieved_ids": ",".join(sorted(set(keys))),
        "expected_ids": ",".join(sorted(expected)),
        "recall": recall,
    }


class EvalRecallStep(PipelineStep):
    """Answer correctness and fact recall per run of goodmem.lab."""

    type = "eval_recall"
    uses = frozenset()

    async def execute(self, ctx: "ExecutionContext") -> StepOutput:
        import pandas as pd

        cfg = self.config
        runs_dir = resolve_step_input_path(ctx, self.name, cfg, "runs_dir", ".")
        dataset = Path(str(cfg.get("dataset", ""))).expanduser()
        if not dataset.is_absolute() and ctx.pipeline.config_path:
            dataset = (ctx.pipeline.config_path.parent / dataset).resolve()
        items = load_items(dataset)
        search_tool = str(cfg.get("search_tool", "search_facts"))

        rows = []
        for run_dir in sorted(runs_dir.glob("*/item*/r*")):
            if not run_dir.is_dir():
                continue
            scenario, item_dir, run_idx = run_dir.parts[-3:]
            item_id = item_dir[len("item") :] if item_dir.startswith("item") else item_dir
            if item_id not in items:
                continue
            rows.append(
                {
                    "scenario": scenario,
                    "item_id": item_id,
                    "run_idx": run_idx,
                    "group": items[item_id].get("group", "unknown"),
                    **score(items[item_id], read_events(run_dir), search_tool),
                }
            )
        df = pd.DataFrame(rows)
        out_runs = resolve_step_artifact_path(
            ctx,
            None,
            self.name,
            "recall_runs.csv",
            cfg,
            key="output_runs",
            default_subdir="results",
            name_keys=(),
            mkdir=True,
        )
        df.to_csv(out_runs, index=False)
        files = [out_runs]
        summary = pd.DataFrame()
        if not df.empty:
            summary = (
                df.groupby(["scenario", "group"])
                .agg(n_runs=("item_id", "count"), answer_correct=("answer_correct", "mean"), recall=("recall", "mean"))
                .round(4)
                .reset_index()
            )
            out_summary = resolve_step_artifact_path(
                ctx,
                None,
                self.name,
                "recall_summary.csv",
                cfg,
                key="output_summary",
                default_subdir="results",
                name_keys=(),
                mkdir=True,
            )
            summary.to_csv(out_summary, index=False)
            files.append(out_summary)
        return StepOutput(data={"df": df, "summary_df": summary}, files=files, metadata={"runs": len(df)})


register_step_type("eval_recall", EvalRecallStep)
