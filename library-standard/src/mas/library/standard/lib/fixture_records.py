#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Writable tool fixtures: a base for mock tools whose backend is a set of records.

A tool fixture (``inputs.tool_fixtures``) is read-only: each call gets a copy of it. A mock tool that
stands in for a service that agents also write to (tickets, issues, documents) needs records it can
change, so that a write is seen by the next read. ``FixtureRecordsTool`` gives such a tool that store:

- the records are seeded once per run from the dataset item, as ``{"records": {table: {id: record}}}``
  under the key ``fixture_key`` of ``by_tool`` (default: ``plugin_id``). A record is flat: its fields are
  strings, numbers, booleans or null, because the checkpoint saves state by declared type;
- they live in the tool's own state, so two runs never share them and a checkpoint carries them;
- a subclass lists its tools and changes the records in place.

::

    class Notes(FixtureRecordsTool):
        plugin_id = "notes"

        def list_tools(self, **_):
            return [{"name": "save_note", "description": "...", "parameters": {...}}]

        def call_tool(self, tool_name, arguments, *, ctx=None, **_):
            self.record(ctx, "note", arguments["id"])["text"] = arguments["text"]
            return "saved"
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mas.runtime.contracts import ToolContract, tool_fixture
from mas.runtime.state import PluginState, state_field
from mas.runtime.state.fields import Stateful

Scalar = str | int | float | bool | None


@dataclass
class FixtureRecordsState(PluginState):
    """The records of a run, by table and id, and whether the seed was applied."""

    tables: dict[str, dict[str, dict[str, Scalar]]] = state_field(default_factory=dict)
    seeded: bool = state_field(False)


class FixtureRecordsTool(ToolContract, Stateful):
    """A mock tool over records the dataset item seeds and the tool may write."""

    plugin_id = "fixture_records"
    #: The ``by_tool`` key of the seed. Empty means ``plugin_id``.
    fixture_key = ""

    def __init__(self) -> None:
        self.state = FixtureRecordsState()

    def table(self, ctx: Any, name: str) -> dict[str, dict[str, Scalar]]:
        """The live records of table *name* by id (empty when the seed has none). Seeds on first use."""
        self._seed(ctx)
        return self.state.tables.setdefault(name, {})

    def record(self, ctx: Any, table: str, key: Any) -> dict[str, Scalar]:
        """The live record *key* of *table*; ``LookupError`` when there is none, as a service would answer."""
        found = self.table(ctx, table).get(str(key))
        if found is None:
            raise LookupError(f"No {table} record {str(key)!r}.")
        return found

    def _seed(self, ctx: Any) -> None:
        if self.state.seeded:  # a restored checkpoint is never seeded again
            return
        self.state.seeded = True
        payload = tool_fixture(ctx, self.fixture_key or self.plugin_id)
        records = payload.get("records") if isinstance(payload, dict) else None
        if records is None:
            return
        if not isinstance(records, dict) or not all(isinstance(rows, dict) for rows in records.values()):
            raise TypeError('a records fixture is {"records": {table: {id: record}}}')
        for table, rows in records.items():
            self.state.tables[str(table)] = {str(key): _flat(table, key, row) for key, row in rows.items()}


def _flat(table: Any, key: Any, row: Any) -> dict[str, Scalar]:
    fields = dict(row or {})
    for name, value in fields.items():
        if not isinstance(value, str | int | float | bool | type(None)):
            raise TypeError(f"record {table}/{key} field {name!r}: a field is a string, number, boolean or null")
    return fields
