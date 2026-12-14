#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared run-agent helpers for mas-runtime headless CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mas.ctl.compile import apply_overrides, load_overlays, merge_agent_overlays
from mas.ctl.overlay import merge_overlay
from mas.ctl.validate import validate_data, validate_file, validation_enabled
from mas.runtime.secrets.manifest import check_manifest
from mas.runtime.spec.source import resolve_manifest_source, resolve_yaml_path


def build_cli_overlay(
    *,
    tools: tuple[str, ...] = (),
    skills: tuple[str, ...] = (),
    memory: str | None = None,
    set_values: tuple[str, ...] = (),
    overrides: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    if not any([tools, skills, memory, set_values, overrides]):
        return None
    spec: dict[str, Any] = {}
    if tools:
        spec["tools"] = {"$op": {"add": list(tools)}}
    if skills:
        spec["skills"] = {"$op": {"add": list(skills)}}
    if memory:
        spec["memory"] = memory
    if set_values:
        context: dict[str, str] = {}
        for kv in set_values:
            if "=" not in kv:
                raise ValueError(f"--set must be KEY=VALUE, got {kv!r}")
            key, value = kv.split("=", 1)
            context[key] = value
        spec["context"] = context
    # Canonical mas/v1 Overlay: the CLI patch (tools/skills/memory/context)
    # goes under spec.patch, matching file overlays. A bare {"spec": {...}}
    # is rejected by normalize_overlay/merge_overlay (which require spec.patch).
    return {
        "apiVersion": "mas/v1",
        "kind": "Overlay",
        "metadata": {"name": "cli-overlay"},
        "spec": {"target": {"kind": "Agent"}, "patch": spec},
    }


def _agent_from_cli_overlay(cli_ov: dict[str, Any]) -> dict[str, Any]:
    """Build a minimal agent manifest from a CLI-only overlay (no YAML manifest).

    ``build_cli_overlay`` now returns a canonical ``kind: Overlay``; when there
    is no base manifest we merge it into an empty ``kind: Agent`` so downstream
    receives an agent manifest, not an overlay document.
    """
    base = {
        "apiVersion": "mas/v1",
        "kind": "Agent",
        "metadata": {"name": "agent"},
        "spec": {"context": {}},
    }
    return merge_overlay(base, cli_ov)


def _manifest_folder(manifest: Path | str | dict[str, Any], anchor: Path) -> Path | None:
    """The folder the agent file is read from: a tool ref an overlay adds is rewritten to reach its file from there.

    A library ref (``samples:agents/x.yaml``) is read from the library, not from the current folder."""
    if isinstance(manifest, dict):
        return anchor
    if isinstance(manifest, Path):
        return manifest.parent
    stripped = manifest.strip()
    if not stripped:
        return anchor
    path = Path(stripped).expanduser()
    return path.resolve().parent if path.is_file() else resolve_yaml_path(stripped, anchor).parent


def pattern_from_manifest(data: dict) -> str:
    dp = (data.get("spec") or {}).get("design_pattern") or {}
    ptype = dp.get("type", "react") if isinstance(dp, dict) else "react"
    return f"{ptype}@v1"


def load_merged_agent_manifest(
    manifest: Path | str | dict[str, Any] | None,
    *,
    manifest_dir: Path | None = None,
    overlays: tuple[str, ...] = (),
    tools: tuple[str, ...] = (),
    skills: tuple[str, ...] = (),
    memory: str | None = None,
    set_values: tuple[str, ...] = (),
    overrides: tuple[str, ...] = (),
    pattern: str | None = None,
    validate: bool = True,
) -> tuple[dict | None, str]:
    """Load agent YAML (path, ref, or inline dict), apply overlays + CLI patches."""
    data = None
    agent_dir: Path | None = None
    if manifest is not None:
        anchor = manifest_dir or (manifest.parent if isinstance(manifest, Path) else Path.cwd())
        if validate and validation_enabled() and isinstance(manifest, Path | str):
            path = manifest if isinstance(manifest, Path) else resolve_yaml_path(manifest.strip(), anchor)
            validate_file(path, kind="agent").raise_if_failed()
        data = resolve_manifest_source(manifest, anchor=anchor)
        agent_dir = _manifest_folder(manifest, anchor)
        check_manifest(data, source="agent manifest" if isinstance(manifest, dict) else str(manifest))
    if data is None:
        cli_ov = build_cli_overlay(
            tools=tools, skills=skills, memory=memory, set_values=set_values, overrides=overrides
        )
        data = _agent_from_cli_overlay(cli_ov) if cli_ov else None
        if data is not None and overrides:
            data, _ = apply_overrides(data, tuple(overrides), root="agent", validate=validate)
        return (data or None), pattern or "react@v1"

    data = merge_agent_overlays(
        data, load_overlays([Path(ov) for ov in overlays], validate=validate), agent_dir or anchor
    )
    cli_ov = build_cli_overlay(tools=tools, skills=skills, memory=memory, set_values=set_values)
    if cli_ov:
        data = merge_overlay(data, cli_ov)
    if overrides:
        data, _ = apply_overrides(data, tuple(overrides), root="agent", validate=validate)
        if validate and validation_enabled():
            validate_data(data, source="CLI overrides", kind="agent").raise_if_failed()
    plugin = pattern or pattern_from_manifest(data)
    return data, plugin


def run_headless_agent(instance, *, query: tuple[str, ...], interactive: bool) -> None:
    """Programmatic headless session (tests / embedders)."""
    from mas.ctl.session.controller import ConversationConfig, SessionController, run_session_loop
    from mas.ctl.ui.stdout import StdoutConversationDisplay

    scripted = list(query)
    controller = SessionController(
        instance=instance,
        display=StdoutConversationDisplay(agent_label="Agent"),
        config=ConversationConfig(single_turn=not interactive and len(scripted) <= 1),
    )
    run_session_loop(controller, interactive=interactive, scripted=scripted)
