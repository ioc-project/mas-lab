#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Expose manifest schemas from package dependencies (no local copies in controller)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mas.ctl.validate.schemas import schema_entries
from mas.lab.schemas.paths import bench_schema_dir, editor_schema_dir
from mas.runtime.spec.source import cached_yaml_document

SchemaFormat = Literal["yaml", "json"]
SchemaSource = Literal["runtime", "bench", "core", "controller"]


@dataclass(frozen=True)
class SchemaEntry:
    id: str
    title: str
    filename: str
    format: SchemaFormat
    source: SchemaSource
    description: str = ""
    path: Path | None = None

    def resolve_path(self) -> Path:
        if self.path is not None:
            return self.path
        if self.source == "bench":
            return bench_schema_dir() / self.filename
        if self.source == "core":
            return editor_schema_dir() / self.filename
        if self.source == "controller":
            return _controller_schema_dir() / self.filename
        raise KeyError(self.source)


def _controller_schema_dir() -> Path:
    return Path(__file__).resolve().parent / "schemas"


def _manifest_entries() -> tuple[SchemaEntry, ...]:
    """The manifest schemas of runtime/ and lab/, from the kind index: title and description are the schema's own."""
    out = []
    for e in schema_entries():
        source = {"runtime": "runtime", "lab": "bench"}.get(e.path.parent.name)
        if source is None:
            continue
        doc = cached_yaml_document(e.path)
        # The first sentence of the description is the summary; the rest is for the schema's reader.
        summary = " ".join(str(doc.get("description") or "").split()).split(". ")[0].rstrip(".")
        schema_id = "pipeline-post" if e.name == "pipeline" else e.name.replace("_", "-")
        title = str(doc.get("title") or e.name)
        out.append(SchemaEntry(schema_id, title, e.path.name, "yaml", source, summary, e.path))
    return tuple(out)


# Registry mirrored by GET /api/schemas — ids align with mas-lab-ui consumption.
SCHEMA_REGISTRY: tuple[SchemaEntry, ...] = (
    *_manifest_entries(),
    # Bench: the Pipeline manifest of the UI and library pipelines is JSON, so the kind index does not hold it
    SchemaEntry(
        "pipeline",
        "Pipeline manifest",
        "pipeline-manifest.schema.json",
        "json",
        "bench",
        "kind: Pipeline — UI / library pipelines",
    ),
    # Controller-local registry (step type catalog for PipelineBuilder)
    SchemaEntry(
        "pipeline-step-types-pre",
        "Pipeline step types (pre)",
        "pipeline-step-types-pre.json",
        "json",
        "controller",
        "Pre-benchmark pipeline steps",
    ),
    SchemaEntry(
        "pipeline-step-types-post",
        "Pipeline step types (post)",
        "pipeline-step-types-post.json",
        "json",
        "controller",
        "Post-benchmark pipeline steps",
    ),
)

_REGISTRY_BY_ID = {entry.id: entry for entry in SCHEMA_REGISTRY}


def list_schemas() -> list[dict]:
    return [
        {
            "id": e.id,
            "title": e.title,
            "format": e.format,
            "source": e.source,
            "filename": e.filename,
            "description": e.description,
        }
        for e in SCHEMA_REGISTRY
    ]


def get_schema_entry(schema_id: str) -> SchemaEntry:
    try:
        return _REGISTRY_BY_ID[schema_id]
    except KeyError as exc:
        raise KeyError(f"Unknown schema id: {schema_id!r}") from exc


def read_schema_text(schema_id: str) -> tuple[SchemaEntry, str]:
    entry = get_schema_entry(schema_id)
    path = entry.resolve_path()
    if not path.is_file():
        raise FileNotFoundError(f"Schema file missing for {schema_id!r}: {path}")
    return entry, path.read_text(encoding="utf-8")
