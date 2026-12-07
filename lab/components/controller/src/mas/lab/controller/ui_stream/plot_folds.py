#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Live and replay ingest: feed each native event to the chat and topology folds (``mas.lab.plots.folds``)."""

from __future__ import annotations

import json
from typing import Any, Callable

from mas.lab.controller.ui_stream.refs import DataSourceRef
from mas.lab.plots.folds import fold_chat_event, fold_topology_event, topology_from_spec


def _blob(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _public_fold(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if not str(key).startswith("_")}


class LivePlotFolds:
    """Per-coordinate chat / topology snapshots."""

    def __init__(self) -> None:
        self._chat: dict[str, dict[str, Any]] = {}
        self._topo: dict[str, dict[str, Any]] = {}

    def apply(
        self,
        emit: Callable[[DataSourceRef, dict[str, Any]], None],
        ref: DataSourceRef,
        record: dict[str, Any],
        *,
        skip: set[str] | None = None,
    ) -> None:
        kind = str(record.get("kind") or "")
        if kind.startswith("custom.") or kind.startswith("series."):
            return
        key = ref.coordinate()
        held = skip or set()
        # Reconstruct chat from native events even when a ui-trace snapshot exists.
        self._fold_chat(emit, ref, key, record)
        if "custom.topology" not in held:
            self._fold_topo(emit, ref, key, record)

    def seed_spec(self, ref: DataSourceRef, snap: dict[str, Any]) -> dict[str, Any]:
        """Remember topology from a spec snapshot so the first GET is not empty."""
        key = ref.coordinate()
        topo = topology_from_spec(snap)
        self._topo[key] = {**topo, "kind": "topology"}
        return {**topo, "kind": "custom.topology.snapshot"}

    def _fold_chat(
        self,
        emit: Callable[[DataSourceRef, dict[str, Any]], None],
        ref: DataSourceRef,
        key: str,
        record: dict[str, Any],
    ) -> None:
        state = self._chat.setdefault(key, {"kind": "chat", "cards": [], "activity": []})
        prev = _blob(state)
        fold_chat_event(state, record)
        if _blob(state) != prev:
            emit(ref, {**_public_fold(state), "kind": "custom.chat.snapshot"})

    def _fold_topo(
        self,
        emit: Callable[[DataSourceRef, dict[str, Any]], None],
        ref: DataSourceRef,
        key: str,
        record: dict[str, Any],
    ) -> None:
        state = self._topo.setdefault(key, {"kind": "topology", "nodes": [], "edges": [], "activity": []})
        prev = _blob(state)
        fold_topology_event(state, record)
        if _blob(state) != prev:
            emit(ref, {**_public_fold(state), "kind": "custom.topology.snapshot"})
