#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""``directory-register``: a ``lifecycle_hook`` that lists each served agent in an agent directory while it runs.

On ``agent.opened`` it builds an OASF 1.1.0 record of the agent (its name, the MAS version and description, the A2A
url as a locator and the served agent card as an ``integration/a2a`` module; authors, skills and domains come from
the row), searches for what an earlier run of the same name, version and author left and withdraws it, publishes the
record and keeps the returned id in memory. On ``agent.closed`` it withdraws that record. There is no state file. A
process that is killed cannot withdraw: the next start replaces the record, and until then it stays.

The record is not checked here: the Directory validates it against the OASF schema when it is pushed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar

from mas.ctl.directory import PUBLISH, SEARCH, WITHDRAW, directory_class, open_directory, require
from mas.library.standard.lib.identity.rules import validate

if TYPE_CHECKING:
    from mas.ctl.directory import AgentDirectory

SCHEMA_VERSION = "1.1.0"  # the OASF version the record follows
A2A_MODULE = "integration/a2a"
A2A_CARD_VERSION = "v0.3.0"  # the A2A card schema ``card_data`` follows
_TAXONOMY = r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+$"
_NODE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {"name": {"type": "string", "pattern": _TAXONOMY}, "id": {"type": "integer"}},
}


def build_record(
    binding: Any, params: Mapping[str, Any], created_at: str, a2a_url: str | None = None
) -> dict[str, Any]:
    """The OASF record of one agent: the data is the caller's, taxonomy is never guessed from names."""
    record: dict[str, Any] = {
        "name": f"{params.get('prefix', '')}{binding.agent_id}",
        "version": binding.version,
        "schema_version": SCHEMA_VERSION,
        "description": binding.description or binding.agent_id,
        "authors": list(params["authors"]),
        "created_at": created_at,
        "skills": [dict(item) for item in params["skills"]],
    }
    if params.get("domains"):
        record["domains"] = [dict(item) for item in params["domains"]]
    url = a2a_url or binding.a2a_url
    if url:
        record["locators"] = [{"type": "url", "urls": [url]}]
    if url and binding.card:
        record["modules"] = [
            {"name": A2A_MODULE, "data": {"card_data": dict(binding.card), "card_schema_version": A2A_CARD_VERSION}}
        ]
    return record


class DirectoryRegisterHook:
    kind: ClassVar[str] = "lifecycle_hook"
    blocking: ClassVar[bool] = True  # `on_error: fail` can stop a start that is not listed
    events: ClassVar[frozenset[str]] = frozenset({"agent.opened", "agent.closed"})
    PARAMS_SCHEMA: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["authors", "skills"],
        "properties": {
            "plugin": {"type": "string", "minLength": 1, "description": "The agent_directory plugin (agntcy-dir)."},
            "directory": {"type": "object", "description": "The params of that plugin; a secret is a reference."},
            "prefix": {"type": "string", "description": "Put before the agent id to give the name of its record."},
            "authors": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
            "skills": {"type": "array", "minItems": 1, "items": _NODE, "description": "OASF skills, e.g. a/b."},
            "domains": {"type": "array", "items": _NODE},
            "dry_run": {"type": "boolean", "description": "Build and log the record, publish nothing."},
        },
        "examples": [
            {
                "directory": {"server_address": "127.0.0.1:8888"},
                "authors": ["kit"],
                "skills": [{"name": "natural_language_processing/text_completion", "id": 10201}],
                "dry_run": True,
            }
        ],
    }

    def __init__(self) -> None:
        self._held: dict[str, tuple[AgentDirectory, str]] = {}  # agent id -> (directory, record id)

    def check(self, run: Any, params: Mapping[str, Any]) -> list[str]:
        problems = [] if run.version else ["MAS field metadata.version is required (it is the record's version)"]
        cls = directory_class(str(params.get("plugin") or "agntcy-dir"))
        if cls is None:
            problems.append(f"the directory plugin {params.get('plugin')!r} is not installed")
        else:
            problems += [f"directory {p}" for p in validate(dict(params.get("directory") or {}), cls.PARAMS_SCHEMA)]
        return problems

    def on(self, event: str, ctx: Any) -> None:
        binding = ctx.binding
        if event == "agent.closed":
            held = self._held.pop(binding.agent_id, None)
            if held is not None:
                held[0].withdraw(held[1])
                ctx.log.info("directory: withdrew agent %s", binding.agent_id)
            return
        if not binding.a2a_url:
            ctx.log.warning("directory-register: agent %s has no A2A url, nothing to list", binding.agent_id)
            return
        params = ctx.params
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = build_record(binding, params, now)
        if params.get("dry_run"):
            ctx.log.info("directory-register: would list %s (dry run)", record["name"])
            return
        directory = open_directory(str(params.get("plugin") or "agntcy-dir"), params.get("directory") or {}, ctx.reveal)
        require(directory, SEARCH)
        require(directory, PUBLISH)
        require(directory, WITHDRAW)
        found = directory.search({"name": record["name"], "version": record["version"], "author": record["authors"][0]})
        for stale in found:
            # a value with a wildcard matches more than the agent's record: withdraw only an exact match
            if (
                stale["name"] == record["name"]
                and stale["version"] == record["version"]
                and record["authors"][0] in stale["authors"]
            ):
                directory.withdraw(stale["id"])  # what a run that was killed left
        self._held[binding.agent_id] = (directory, directory.publish(record))
        ctx.log.info("directory: listed agent %s", binding.agent_id)
