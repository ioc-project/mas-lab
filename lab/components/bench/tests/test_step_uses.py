#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""A pipeline step says what infra it uses (``uses``), and the shipped steps say it truthfully."""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest
from mas.lab.benchmark.pipeline.core import STEP_CAPABILITIES, PipelineStep, check_step_uses, step_uses

# Names that mean a step reaches the infra, by capability. A module that imports or calls one of these
# must declare the capability; a step that declares it must reach one. Indirect use (a helper that calls
# a model) is not seen here: such a step is listed in ``INDIRECT`` with the helper it goes through.
CLIENTS = {
    "llm": {
        "openai",
        "litellm",
        "complete_json",
        "resolve_judge_model",
        "install_openai_llm_service",
        "output_token_kwargs",
        "judge_client",
    },
    "embeddings": {"embeddings", "default_openai_embed_fn"},
    "http": {"httpx", "requests", "aiohttp", "urllib", "urlopen", "clickhouse_http"},
    "db": {"neo4j", "GraphDatabase"},
}
INDIRECT = {
    "export_otel": "http",  # sends to a collector through mas.library.telemetry.collector.otlp
    "clickhouse_dump": "http",  # clickhouse over http, through mas.library.telemetry
    "neo4j_push": "db",  # through mas.library.kg
    "neo4j_dump": "db",
}


class _Undeclared(PipelineStep):
    async def execute(self, ctx):  # pragma: no cover - never run
        raise NotImplementedError


class _Declared(PipelineStep):
    uses = frozenset({"llm"})

    async def execute(self, ctx):  # pragma: no cover - never run
        raise NotImplementedError


class _DeclaredChild(_Declared):
    pass


class _Bogus(PipelineStep):
    uses = frozenset({"gpu"})

    async def execute(self, ctx):  # pragma: no cover - never run
        raise NotImplementedError


def _spec(cls: type) -> dict:
    return {"name": "s", "type": f"{__name__}:{cls.__name__}"}


def test_a_step_that_does_not_declare_uses_is_reported_not_refused() -> None:
    assert _Undeclared.declared_uses() is None
    assert check_step_uses([_spec(_Undeclared), _spec(_Declared)], base_dir=Path(".")) == ["s"]


def test_a_declared_step_is_accepted_and_a_subclass_inherits_it() -> None:
    assert check_step_uses([_spec(_Declared), _spec(_DeclaredChild)], base_dir=Path(".")) == []
    assert _DeclaredChild.declared_uses() == frozenset({"llm"})
    assert step_uses(f"{__name__}:_DeclaredChild", base_dir=Path(".")) == frozenset({"llm"})


def test_a_capability_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ValueError, match=r"unknown uses \['gpu'\]"):
        check_step_uses([_spec(_Bogus)], base_dir=Path("."))


def test_a_step_type_that_does_not_resolve_is_left_to_the_run() -> None:
    assert check_step_uses([{"name": "x", "type": "no_such_step_type"}], base_dir=Path(".")) == []


def _step_source(manifest: Path, module: str) -> Path:
    parts = module.split(".")
    rel = Path(*parts).with_suffix(".py")
    stripped = Path(*parts[1:]).with_suffix(".py") if len(parts) > 1 else rel
    for candidate in (
        manifest.parent / "src" / rel,
        manifest.parent.parent / "src" / rel,
        manifest.parent / rel,
        manifest.parent / stripped,
        manifest.parent.parent / stripped,
    ):
        if candidate.is_file():
            return candidate
    raise AssertionError(f"no source for {module} from {manifest}")


def reached(source: str) -> set[str]:
    """Capabilities whose client names the module imports or uses."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.update(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            names.update((node.module or "").split("."))
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return {capability for capability, clients in CLIENTS.items() if clients & names}


def test_the_scan_sees_a_client_the_step_does_not_declare() -> None:
    """Mutation check: a module that imports openai reaches ``llm``, so a step with no ``llm`` fails the guard."""
    assert reached("import openai\n") == {"llm"}
    assert reached("from mas.x import complete_json\n") == {"llm"}
    assert reached("import os\n") == set()


def test_every_shipped_step_declares_the_infra_it_uses() -> None:
    import yaml

    root = Path(__file__).resolve().parents[4]
    skip = {".venv", "node_modules", ".git"}
    undeclared: list[str] = []
    wrong: list[str] = []
    seen = 0
    for manifest in sorted(root.rglob("library.yaml")):
        if skip & set(manifest.parts):
            continue
        for row in (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("plugins") or []:
            if row.get("type") != "step":
                continue
            seen += 1
            name = str(row["name"])
            rel = f"{manifest.relative_to(root)}:{name}"
            attributes = row.get("attributes") or {}
            if "uses" not in attributes:
                undeclared.append(rel)
                continue
            declared = set(attributes["uses"] or ())
            if declared - STEP_CAPABILITIES:
                wrong.append(f"{rel} declares unknown {sorted(declared - STEP_CAPABILITIES)}")
            found = reached(_step_source(manifest, str(row["module"])).read_text(encoding="utf-8"))
            if name in INDIRECT:
                found.add(INDIRECT[name])
            if found != declared:
                wrong.append(f"{rel} declares {sorted(declared)} but its code reaches {sorted(found)}")
    assert seen > 50
    assert undeclared == []
    assert wrong == []


def test_every_lab_local_step_declares_the_infra_it_uses() -> None:
    """Steps that a lab names by class path say ``uses`` on the class, and reach no client they leave out."""
    root = Path(__file__).resolve().parents[4]
    sources = sorted(root.glob("labs/*/*/steps/*.py"))
    assert sources, "no lab-local steps found"
    for source in sources:
        text = source.read_text(encoding="utf-8")
        if ' type = "' not in text:
            continue
        assert "uses = frozenset(" in text, f"{source.relative_to(root)} does not declare `uses`"
        assert not reached(text), f"{source.relative_to(root)} reaches {sorted(reached(text))} but declares none"
