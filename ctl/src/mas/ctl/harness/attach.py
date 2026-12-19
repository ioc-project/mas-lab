#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Run an agent by a harness the Flavour binds it to: ``bind.agents.<id>.harness`` names an ``Application`` endpoint.

The harness is attached (it already runs, nothing is started) and the agent's loop is ``a2a-harness`` on the endpoint.
The Agent spec says nothing about it: the native loop is the default executor, a harness is an alternative one.
"""

from __future__ import annotations

import copy
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from mas.ctl.harness import HarnessError

LOOP_TYPE = "a2a-harness"
# The Agent fields a harness acts on, by the protocol of its endpoint: one row per kind of harness.
AGENT_FIELDS = ("name", "description", "instructions", "model", "tools", "skills", "permissions", "limits", "loop")
HONOURED = {"a2a": frozenset({"name", "description"})}  # the agent card side


class Attached(NamedTuple):
    protocol: str
    url: str
    description: str  # what the endpoint row says the agent is, or ""


def external_member_manifest(name: str) -> Path:
    """A file holding the thin Agent a harness-only member is served as: its name and a placeholder description.

    The member has no Agent spec (an agency entry without ``ref``), so this stub only carries the agent's identity
    to the code that serves an Agent manifest. ``serve`` replaces the description by the endpoint row's. The folder is
    removed when the command ends.
    """
    import click
    import yaml

    folder = Path(tempfile.mkdtemp(prefix="mas-harness-"))
    click.get_current_context().call_on_close(lambda: shutil.rmtree(folder, ignore_errors=True))
    stub = {"apiVersion": "mas/v1", "kind": "Agent", "metadata": {"name": name}, "spec": {"description": name}}
    path = folder / f"{name}.yaml"
    path.write_text(yaml.safe_dump(stub), encoding="utf-8")
    return path


def bound_name(agent_id: str, infra: Any, flavour_spec: Mapping[str, Any] | None = None) -> str | None:
    """The endpoint name ``bind.agents.<id>.harness`` gives the agent: from the bound infra, else the Flavour."""
    name = (getattr(infra, "agent_harness", None) or {}).get(agent_id)
    if name is None:
        bind = (flavour_spec or {}).get("bind") or {}
        name = ((bind.get("agents") or {}).get(agent_id) or {}).get("harness")
    return str(name) if name else None


def bound_endpoint(agent_id: str, name: str, infra: Any) -> Attached:
    """The endpoint ``name`` an agent is attached at, or a :class:`HarnessError` naming the agent."""
    from mas.ctl.infra.resolve import application_endpoint_usage
    from mas.runtime.spec.endpoint_usage import CONNECT

    row = (getattr(infra, "applications", None) or {}).get(name)
    if not isinstance(row, dict):
        raise HarnessError(
            f"Agent {agent_id!r}: bind.agents.{agent_id}.harness names {name!r}, which is no Application endpoint "
            "(a managed service comes in a later stage)"
        )
    if CONNECT not in application_endpoint_usage(row):
        raise HarnessError(f"Agent {agent_id!r}: Application {name!r} must have usage: connect to be attached")
    url, protocol = str(row.get("url") or "").strip(), str(row.get("protocol") or "")
    if not url or protocol != "a2a":
        raise HarnessError(f"Agent {agent_id!r}: Application {name!r} must be protocol: a2a with a url")
    return Attached(protocol, url, str(row.get("description") or ""))


def harness_loop(
    manifest: dict[str, Any], infra: Any, *, agent_id: str, name: str, external: bool = False
) -> dict[str, Any]:
    """The manifest ``serve`` hosts for an agent bound to the endpoint ``name``: its loop is ``a2a-harness``.

    ``external``: the agent has no Agent spec; its card description is the endpoint row's ``description``, else
    "agent run by the harness <name>".
    """
    if (manifest.get("spec") or {}).get("loop") is not None:
        raise HarnessError(f"Agent {agent_id!r} has spec.loop and is bound to a harness: the harness sets the loop")
    attached = bound_endpoint(agent_id, name, infra)
    served = copy.deepcopy(manifest)
    served["spec"]["loop"] = {"type": LOOP_TYPE, "params": {"url": attached.url}}
    if external:
        served["spec"]["description"] = attached.description or f"agent run by the harness {name}"
    return served


def compile_lines(
    agent_ids: list[str], infra: Any, flavour_spec: Mapping[str, Any] | None, external: frozenset[str] = frozenset()
) -> list[str]:
    """One line per agent bound to a harness: the endpoint, the loop, and which Agent fields apply and which do not.

    An ``external`` agent has no Agent spec, so there is nothing to ignore and no list of fields not applied.
    """
    lines: list[str] = []
    for agent_id in agent_ids:
        name = bound_name(agent_id, infra, flavour_spec)
        if name is None:
            continue
        attached = bound_endpoint(agent_id, name, infra)
        head = f"harness: agent {agent_id}"
        if agent_id in external:
            lines.append(
                f"{head} (external, no Agent spec) -> endpoint {name} (attached) "
                f"-> loop {LOOP_TYPE} at {attached.url}; "
                "fields applied: name, description (from the endpoint row)"
            )
            continue
        honoured = HONOURED[attached.protocol]
        applied = [f for f in AGENT_FIELDS if f in honoured]
        ignored = [f for f in AGENT_FIELDS if f not in honoured]
        lines.append(
            f"{head} -> endpoint {name} (attached) -> loop {LOOP_TYPE} at {attached.url}; "
            f"fields applied: {', '.join(applied)}; not applied: {', '.join(ignored)}"
        )
    return lines
