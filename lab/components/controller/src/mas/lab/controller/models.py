#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Pydantic request/response models for the FastAPI controller API."""

from __future__ import annotations

from typing import Annotated, Optional

from mas.lab.controller.path_safety import validate_name
from pydantic import AfterValidator, AliasChoices, BaseModel, Field

# A name that becomes a file or directory name: the name allow-list, no path separator, no ``..``.
FileName = Annotated[str, AfterValidator(validate_name)]


def _file_name_keys(value: dict[str, str]) -> dict[str, str]:
    for key in value:
        validate_name(key)
    return value


class ValidateRequest(BaseModel):
    manifest_yaml: str = Field(
        ...,
        description="Full YAML manifest content to validate (agent or MAS)",
    )


class SaveOverlayRequest(BaseModel):
    name: FileName = Field(..., description="Overlay name (used as filename, without .yaml)")
    content: str = Field(..., description="Full overlay YAML content")
    run_validation: bool = Field(default=True, description="Validate against schema before saving")


class RunAgentRequest(BaseModel):
    manifest_yaml: str = Field(..., description="Full agent YAML manifest content to run")
    query: str = Field(..., description="The question to send to the agent")
    flavour: Optional[str] = Field(
        default=None,
        description="Flavour name (e.g., 'local', 'local-benchmark')",
    )
    session_id: Optional[str] = Field(
        default=None,
        description="Stable session id for multi-turn chat memory",
    )
    verbose: bool = Field(
        default=False,
        description="Deprecated: chat runs in-process without CLI stdout",
    )
    no_cache: bool = Field(default=True, description="Clear web search cache before running")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class MultiTurnRequest(BaseModel):
    manifest_yaml: str = Field(..., description="Full agent YAML manifest content to run")
    queries: list[str] = Field(
        ...,
        min_length=1,
        description="Ordered list of queries for a multi-turn conversation",
    )
    overlays: list[str] = Field(
        default_factory=list,
        description="Overlay filenames to apply (relative to library dir)",
    )
    flavour: Optional[str] = Field(default=None, description="Flavour name")
    verbose: bool = Field(default=True, description="Enable verbose output")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class RunMASRequest(BaseModel):
    manifest_yaml: str = Field(
        default="",
        description="Full MAS YAML. Ignored when mas_path is set.",
    )
    mas_path: Optional[str] = Field(
        default=None,
        description="MAS file relative to the library root (preferred: keeps agent refs valid).",
    )
    query: str = Field(..., description="The question to send to the MAS")
    overlays: list[str] = Field(
        default_factory=list,
        description="Overlay names or paths relative to the library dir",
    )
    infra_refs: list[str] = Field(
        default_factory=list,
        description="If set, only these infra files are passed to mas-ctl (no directory glob).",
    )
    demo_ui_ingest_url: Optional[str] = Field(
        default=None,
        description="When set, mas-ctl POSTs live native records to this demo-ui ingest URL.",
    )
    demo_ui_ref: Optional[dict] = Field(
        default=None,
        description="Data-source ref stamped onto live ingest records.",
    )
    flavour: Optional[str] = Field(default=None, description="Flavour name")
    verbose: bool = Field(default=True, description="Enable verbose output")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class SaveDatasetRequest(BaseModel):
    name: str = Field(..., description="Dataset filename (e.g. my-dataset.yaml)")
    content: str = Field(..., description="Full dataset YAML content")


class ExperimentRunRequest(BaseModel):
    experiment_yaml: str = Field(
        ...,
        description="Experiment filename or path relative to the library root",
    )
    query: str = Field(
        default="",
        description="Optional prompt override shown in the demo-ui selector",
    )
    infra_refs: list[str] = Field(
        default_factory=list,
        description="Extra infra files relative to the library root (LLM cache, model pin)",
    )
    demo_ui_ingest_url: Optional[str] = Field(
        default=None,
        description="When set, the in-process worker POSTs live native records here",
    )
    demo_ui_ref: Optional[dict] = Field(
        default=None,
        description="Data-source ref stamped onto live ingest records",
    )
    force: bool = Field(default=True, description="Force a new run even if a previous exists")
    max_runs: Optional[int] = Field(default=1, description="Cap n_runs for a live experiment")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class BenchmarkRunRequest(BaseModel):
    experiment_yaml: str = Field(
        ...,
        description="Full experiment YAML content, or a filename relative to the library dir",
    )
    progress: bool = Field(default=True, description="Show progress bar")
    max_runs: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices("max_runs", "n_runs"),
        description="Override n_runs from config",
    )
    force: bool = Field(default=True, description="Force a new run even if a previous exists")
    flavour: Optional[str] = Field(default=None, description="Flavour name")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class BenchmarkAnalyzeRequest(BaseModel):
    run: str = Field(..., description="Run folder name under the labs root, or path of a run folder")
    experiment_yaml: Optional[str] = Field(
        default=None,
        description="Optional experiment YAML path when auto-detect fails",
    )
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class BenchmarkExportRequest(BaseModel):
    run: str = Field(..., description="Run folder name under the labs root, or path of a run folder")
    output: Optional[str] = Field(default=None, description="Output .tar.gz path (default: cwd)")
    include_trace_cache: bool = Field(default=True, description="Pack trace-cache entries")
    dry_run: bool = Field(default=False, description="List archive contents without writing")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class BenchmarkImportRequest(BaseModel):
    tarball: str = Field(..., description="Path to .tar.gz produced by benchmark export")
    output_dir: Optional[str] = Field(default=None, description="Restore benchmark output here")
    trace_cache_dir: Optional[str] = Field(default=None, description="Restore trace-cache entries here")
    dry_run: bool = Field(default=False, description="Inspect archive without writing")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class PipelineRunRequest(BaseModel):
    pipeline_yaml: str = Field(
        default="pipelines/full-pipeline-topology-comparison.yaml",
        description="Pipeline YAML path (relative to library dir)",
    )
    only: list[str] = Field(
        default_factory=list,
        description="Run only these steps (e.g., ['extract', 'evaluate'])",
    )
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class SavePipelineRequest(BaseModel):
    name: FileName = Field(..., description="Pipeline name (used as filename, without .yaml)")
    content: str = Field(..., description="Full pipeline YAML content")
    run_validation: bool = Field(default=True, description="Validate against schema before saving")


class SaveExperimentRequest(BaseModel):
    name: FileName = Field(..., description="Experiment name (used as filename, without .yaml)")
    content: str = Field(..., description="Full experiment YAML content")


class EvalOutputRequest(BaseModel):
    events_file: str = Field(
        ...,
        description="Path to events.jsonl (relative to library dir or absolute)",
    )
    metrics: list[str] = Field(
        default=["answer_relevancy"],
        description="Metric names to compute",
    )
    model: str = Field(default="azure/gpt-4o", description="LLM judge model")
    timeout: Optional[int] = Field(default=None, ge=1, description="Timeout in seconds. Unset: no limit.")


class SaveMASResourceRequest(BaseModel):
    mas_name: FileName = Field(..., description="MAS name (becomes the app folder name under apps/)")
    mas_yaml: str = Field(..., description="MAS manifest YAML content")
    agents: Annotated[dict[str, str], AfterValidator(_file_name_keys)] = Field(
        default_factory=dict,
        description="Map of agent name → agent YAML content (stored in apps/<mas_name>/agents/)",
    )
